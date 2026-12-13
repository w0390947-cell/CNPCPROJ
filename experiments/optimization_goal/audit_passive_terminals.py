"""Complete direction accounting at passive terminal leaves in a matched native prefix."""

import argparse
import gzip
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from pydantic_core import from_json

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from tools.measure_yanan_cluster_objectives import (
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)


def classify(p0, p1, q0, q1, shunt):
    """No local generators or taps to other lines. Assume a passive series element."""
    if min(p0, p1) > 0:
        return "forced_export"
    if not (p0 or p1 or q0 or q1 or shunt):
        return "zero_exchange"
    return "unresolved"


def terminals(prepared, profiles, summary):
    leaves = []
    records = []
    for i, (region, identity, (name, profile)) in enumerate(
        zip(
            prepared.domain.regions, prepared.identities, profiles.profiles, strict=True
        )
    ):
        net = region.network
        ids = identity.branch_ids
        if (
            name != region.region
            or len(set(ids)) != len(net.branches)
            or len(ids) != len(net.branches)
            or summary["regional_network"][name]["minimum_voltage_pu"] <= 0
        ):
            raise ValueError("invalid topology or voltage coverage")
        for point in yanan_line_meter_points(
            name, profile.study.daily_power_factor_lines
        ):
            branch = point.flow_branch_id
            share = point.parallel_meter.power_fraction if point.parallel_meter else 1.0
            if not 0 < share <= 1:
                raise ValueError("invalid share")
            row = dict(
                region=name,
                line=point.branch_id,
                station=point.station_bus,
                branch=branch,
                share=share,
            )
            records.append(row)
            if branch not in ids:
                row.update(status="outside_active_tree")
                continue
            idx = ids.index(branch)
            edge = net.branches[idx]
            child = edge.child
            if net.buses[child] == point.station_bus and edge.parent == net.slack:
                proof = summary["minimum_receiving_mw"][name].get(str(idx))
                if proof is None or not proof >= 0:
                    raise ValueError("no root receiving evidence")
                row.update(
                    status="receiving_proven", lower_mw=lower(F(proof) * F(share))
                )
            elif (
                net.buses[edge.parent] == point.station_bus
                and edge.r_pu >= 0
                and not any(b.parent == child for b in net.branches)
                and not any(d.bus == net.buses[child] for d in region.devices.resources)
            ):
                row.update(
                    status="pending",
                    subtree=net.buses[child],
                    shunt=net.shunt_q_mvar[child],
                    forced_export=0,
                    zero_exchange=0,
                    unresolved=0,
                    energy=F(),
                )
                leaves.append((i, net.buses, child, row))
            else:
                row.update(status="requires_subtree_proof")
    return records, leaves


def audit(path):
    raw = path.read_bytes()
    summary = json.loads(raw)
    frozen, profiles, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    if (
        summary["scope"]
        != "matched_open_prefix_metering_not_full_day_or_independent_controller_replay"
        or frozen.revision != summary["case_sha256"]
        or source_digest() != summary["source_sha256"]
        or summary["recorded_certified_intervals_per_region"] != 60 * summary["minutes"]
        or any(
            sha256(Path(__file__).with_name(k + ".py").read_bytes()).hexdigest() != v
            for k, v in summary["scripts"].items()
        )
    ):
        raise ValueError("unbound prefix")
    records, leaves = terminals(prepared, profiles, summary)
    digest = sha256()
    with gzip.open(path.with_suffix(".snapshot.jsonl.gz"), "rb") as stream:
        for minute in range(summary["minutes"]):
            line = stream.readline()
            digest.update(line)
            step = from_json(line, allow_inf_nan=False)
            if step["minute"] != minute:
                raise ValueError("clock gap")
            for i, ids, j, row in leaves:
                ext = step["simulation"][i]["external"]
                samples = ext["samples"]
                if tuple(ext["bus_ids"]) != ids or len(samples) != 61:
                    raise ValueError("axis mismatch")
                for u, v in zip(samples[:-1], samples[1:], strict=True):
                    p0, p1 = u["load_p_mw"][j], v["load_p_mw"][j]
                    outcome = classify(
                        p0, p1, u["load_q_mvar"][j], v["load_q_mvar"][j], row["shunt"]
                    )
                    row[outcome] += 1
                    if outcome == "forced_export":
                        row["energy"] += (F(p0) + F(p1)) * F(row["share"]) / 7200
            if (minute + 1) % 60 == 0:
                print(minute + 1, flush=True)
        if stream.read(1) or digest.hexdigest() != summary["snapshot_decoded_sha256"]:
            raise ValueError("snapshot mismatch")
    for _, _, _, row in leaves:
        row["export_lower_mwh"] = lower(row.pop("energy"))
        row["status"] = (
            "export_proven"
            if row["forced_export"]
            else "unresolved"
            if row["unresolved"]
            else "zero_exchange_proven"
        )
    return dict(
        prefix_sha256=sha256(raw).hexdigest(),
        source=source_digest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        minutes=summary["minutes"],
        scope="model_terminals_conditional_on_paired_native_affine_coverage",
        terminals=records,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = audit(args.prefix)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
