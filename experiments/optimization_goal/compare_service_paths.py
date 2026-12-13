"""Pair two audited service archives by physical data and compare actual dispatch."""

import argparse
import json
from hashlib import file_digest, sha256
from math import fsum
from pathlib import Path

import ijson


def checked_report(path):
    raw = path.read_bytes()
    report = json.loads(raw)
    audit = json.loads(path.with_name(path.stem + "-audit.json").read_bytes())
    if (
        report["failure"] or audit["report_sha256"] != sha256(raw).hexdigest()
        or report["replayed_minutes"] != audit["minutes"] or report["source_sha256"] != audit["source_sha256"]
    ):
        raise ValueError("missing matching audit")
    return report


def read_domain(stream, report):
    if file_digest(stream, "sha256").hexdigest() != report["safety_sha256"]:
        raise ValueError("archive changed since audit")
    stream.seek(0)
    domain = next(ijson.items(stream, "domain", use_float=True))
    stream.seek(0)
    domain.pop("context_id")
    domain["policy"].pop("group_native_ac", None)
    return domain


def compare(first, second):
    old, new = checked_report(first), checked_report(second)
    for field in ("case_sha256", "study_prefix_sha256", "request", "objective", "replayed_minutes"):
        if old[field] != new[field]:
            raise ValueError(f"mismatched {field}")
    changed = []
    device_changes = []
    end_changes = []
    energy = [{}, {}]
    count = 0
    with first.with_suffix(".safety.json").open("rb") as a, second.with_suffix(".safety.json").open("rb") as b:
        domain = read_domain(a, old)
        if domain != read_domain(b, new):
            raise ValueError("different physical model or control configuration")
        rows = zip(ijson.items(a, "steps.item", use_float=True), ijson.items(b, "steps.item", use_float=True), strict=True)
        for minute, (left, right) in enumerate(rows):
            if (
                left["minute"] != minute or right["minute"] != minute or left["observed"] != right["observed"]
                or (not minute and left["before"] != right["before"])
            ):
                raise ValueError(f"opening or clock mismatch at {minute}")
            if left["commands"] != right["commands"]:
                changed.append(minute)
            if left["after"] != right["after"]:
                end_changes.append(minute)
            for region, x, y in zip(domain["regions"], left["simulation"], right["simulation"], strict=True):
                if x["external"] != y["external"]:
                    raise ValueError(f"external input mismatch at {minute}")
                if x["device"] != y["device"]:
                    device_changes.append((minute, region["region"]))
                for index, trace in enumerate((x, y)):
                    samples = trace["device"]["samples"]
                    if [s["elapsed_seconds"] for s in samples] != list(range(61)):
                        raise ValueError("native second rows required")
                    for j, device in enumerate(region["devices"]["resources"]):
                        values = energy[index].setdefault(device["kind"], [])
                        values.append(fsum(s["state"]["p_mw"][j] for s in samples[:-1]) / 3600)
            count += 1
    if count != old["replayed_minutes"]:
        raise ValueError("missing minute")
    return dict(
        minutes=count, changed_command_minutes=changed, changed_endpoint_minutes=end_changes,
        changed_region_minutes=device_changes,
        reports=[dict(
            safety_sha256=r["safety_sha256"], seconds=r["seconds"], sampled=r["outcomes"]["sampled"],
            device_opening_sample_mwh={key: fsum(vals) for key, vals in e.items()},
        ) for r, e in zip((old, new), energy, strict=True)],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    paired = compare(args.first, args.second)
    with args.output.open("x", encoding="utf8") as target:
        json.dump(dict(script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(), **paired),
                  target, indent=2, allow_nan=False)
