"""Trace model connection voltages without inferring legal boundaries or fault behavior."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path


def unique(rows, key):
    index = {key(row): row for row in rows}
    if len(index) != len(rows):
        raise ValueError("ambiguous identifier")
    return index


def inventory(raw):
    data = json.loads(raw)
    profile = data["fleet_profile"]
    (region,) = data["network"]["regions"]
    network = profile["network"]
    buses = unique(network["buses"], lambda x: x["bus_id"])
    diagram = unique(region["nodes"], lambda x: x["id"])
    assets = unique(region["resources"], lambda x: (x["kind"], x["id"]))

    def voltage(bus):
        value = buses[bus]["nominal_voltage_kv"]
        if not 0 < value < float("inf") or value != diagram[bus]["voltage_kv"]:
            raise ValueError("unresolved nominal voltage")
        return value

    pcc = network["pcc_bus_id"]
    rows = []
    for kind in ("wind", "pv", "storage", "svg"):
        for item in profile[kind]:
            uid, bus = item["id"], item["bus"]
            if assets.pop((kind, uid))["node"] != bus:
                raise ValueError("connection point differs between models")
            rows.append(dict(kind=kind, id=uid, bus=bus, nominal_kv=voltage(bus)))
    if assets:
        raise ValueError("unmatched assets in diagram")
    return dict(
        case_sha256=sha256(raw).hexdigest(),
        model_pcc=pcc,
        model_pcc_kv=voltage(pcc),
        profile_step_minutes=profile["step_minutes"],
        equipment=rows,
        grid_ownership="unverified",
        synchronized_event_records="not_in_day_profile",
    )


def collect(paths):
    cases = unique(
        [dict(case=path.stem, **inventory(path.read_bytes())) for path in paths],
        lambda x: x["case"],
    )
    counts = Counter(
        f"{r['kind']}_{r['nominal_kv']:g}kV"
        for case in cases.values()
        for r in case["equipment"]
    )
    return dict(
        script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
        scope="model_mapping_only_no_automatic_event_classification",
        counts=counts,
        cases=cases,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    paths = sorted(args.cases.glob("*-day.json"))
    if not paths:
        parser.error("no day cases")
    result = collect(paths)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
    print(result["counts"])
