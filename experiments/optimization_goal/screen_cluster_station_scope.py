"""Conditionally require station import at every energized meter, without changing the ledger."""

import argparse
import gzip
import json
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.studies.api import simulate_execution_path
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    certify_cluster_finite_step,
    cluster_model_at,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterRegionDomain,
    ClusterSafetyDomain,
    ClusterSafetyStep,
)
from tools.measure_yanan_cluster_objectives import (
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)


def station_scope(region, identity, meters):
    net = region.network
    ids = identity.branch_ids
    if len(ids) != len(net.branches) or len(ids) != len(set(ids)):
        raise ValueError("invalid branch identity")
    children = set(region.required_receiving_branches)
    parents = set(region.required_parent_receiving_branches)
    records = []
    for m in meters:
        row = dict(
            line=m.branch_id,
            branch=m.flow_branch_id,
            station=m.station_bus,
            share=m.parallel_meter.power_fraction if m.parallel_meter else 1,
        )
        if not 0 < row["share"] <= 1:
            raise ValueError("invalid meter share")
        if m.flow_branch_id not in ids:
            row.update(side="not_in_service_tree")
        else:
            j = ids.index(m.flow_branch_id)
            b = net.branches[j]
            if net.buses[b.child] == m.station_bus:
                children.add(j)
                row.update(side="child", index=j)
            elif net.buses[b.parent] == m.station_bus:
                parents.add(j)
                row.update(side="parent", index=j)
            else:
                raise ValueError("unmatched station")
        records.append(row)
    tagged = ClusterRegionDomain.model_validate(
        {
            **region.model_dump(),
            "required_receiving_branches": tuple(sorted(children)),
            "required_parent_receiving_branches": tuple(sorted(parents)),
        }
    )
    return tagged, records


def trial(domain, step):
    minute = step.minute
    before = tuple(map(point_box, step.before))
    try:
        result = certify_cluster_finite_step(domain, before, step.commands, minute)
        forecast = dict(branch_minima=result.receiving_lower_mw_by_region)
    except ValueError as exc:
        forecast = dict(rejected=str(exc))
    native = {}
    for i, region in enumerate(domain.regions):
        trace = simulate_execution_path(
            cluster_model_at(region, minute),
            step.before[i],
            step.commands[i],
            region.network,
            step.observed[i].load_p_mw,
            step.observed[i].load_q_mvar,
            start_seconds=minute * 60,
            context_id=domain.context_id,
            external=step.simulation[i].external,
            receiving_branches=region.required_receiving_branches,
            parent_receiving_branches=region.required_parent_receiving_branches,
            group_native_ac=True,
        )
        if (
            trace.device != step.simulation[i].device
            or len(trace.interval_certified) != 60
        ):
            raise ValueError("different physical execution")
        native[region.region] = dict(
            failure=trace.failure,
            branch_minima=trace.feeder_receiving_lower_mw,
            interval_counts=sum(trace.interval_certified),
        )
    return dict(minute=minute, forecast=forecast, native=native)


def run(prefix, minutes):
    raw = prefix.read_bytes()
    info = json.loads(raw)
    frozen, profiles, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    if (
        not minutes
        or not 0 <= min(minutes) <= max(minutes) < info["minutes"]
        or len(minutes) != len(set(minutes))
        or info["case_sha256"] != frozen.revision
    ):
        raise ValueError("invalid trial family or selection")
    regions = []
    ledger = {}
    for region, identity, (name, profile) in zip(
        prepared.domain.regions, prepared.identities, profiles.profiles, strict=True
    ):
        if name != region.region:
            raise ValueError("region order mismatch")
        tagged, rows = station_scope(
            region,
            identity,
            yanan_line_meter_points(name, profile.study.daily_power_factor_lines),
        )
        regions.append(tagged)
        ledger[name] = rows
    domain = bind_cluster_domain(
        ClusterSafetyDomain.model_validate(
            {
                **prepared.domain.model_dump(),
                "regions": regions,
            }
        )
    )
    digest = sha256()
    selected = []
    with gzip.open(prefix.with_suffix(".snapshot.jsonl.gz"), "rb") as fp:
        for k, line in enumerate(fp):
            digest.update(line)
            if k in minutes:
                step = ClusterSafetyStep.model_validate_json(line)
                if (
                    step.minute != k
                    or step.observed != prepared.observe(k)
                    or tuple(t.external for t in step.simulation)
                    != prepared.external(k)
                ):
                    raise ValueError("unmatched external measurements")
                selected.append(step)
    if digest.hexdigest() != info["snapshot_decoded_sha256"] or len(selected) != len(
        minutes
    ):
        raise ValueError("snapshot mismatch")
    rows = []
    for step in selected:
        item = trial(domain, step)
        print(
            step.minute,
            item["forecast"].get("rejected"),
            [k for k, r in item["native"].items() if r["failure"]],
            flush=True,
        )
        rows.append(item)
    return dict(
        scope="conditional_all_station_import_screen_no_meter_reclassification",
        case=frozen.revision,
        source=source_digest(),
        input=sha256(raw).hexdigest(),
        context=domain.context_id,
        ledger=ledger,
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        rows=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--minutes", type=int, nargs="+", required=True)
    args = parser.parse_args()
    result = run(args.prefix, args.minutes)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
