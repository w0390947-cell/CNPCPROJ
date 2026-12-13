"""Evaluate a distributed loss-directed startup schedule on the frozen service clock."""

import argparse
import json
from hashlib import file_digest, sha256
from pathlib import Path
from time import perf_counter

import ijson

from oilfield_energy.bootstrap.adapters.cluster_finite_plan import _planning_ports, _segment
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    cluster_finite_continuation,
    combine_objectives,
    verify_cluster_continuation,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterContinuation
from oilfield_energy.workflows.cluster_execution.loss_recovery import _opening_loss_scorer
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .audit_cluster_service import rebuild_prefix


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--headroom", type=float, choices=(0, 0.5, 1), default=0)
    args = parser.parse_args()
    report = json.loads(args.report.read_bytes())
    frozen, inputs, _ = prepare_yanan_objective_case(Path("artifacts/research-versions"), SecondInputPolicy())
    prepared, _ = rebuild_prefix(report, inputs)
    domain = bind_cluster_domain(prepared.domain)
    with args.report.with_suffix(".safety.json").open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != report["safety_sha256"]:
            raise ValueError("backup archive differs")
        stream.seek(0)
        original = ClusterContinuation.model_validate(next(ijson.items(stream, "initial_continuation", use_float=True)))
    if frozen.revision != report["case_sha256"] or domain.context_id != original.context_id:
        raise ValueError("must use the identical opening domain")
    size = report["replayed_minutes"]
    budget = report["objective"]["voltage_budget_pu2"]
    if size != len(original.commands) or report["request"]["steps"] != 4:
        raise ValueError("requires a complete four-period window")
    targets = {}
    for task in domain.energy_targets:
        band = targets.setdefault(task.minute, {}).setdefault(task.region, {})
        low, high = band.get(task.device_id, (task.low_mwh, task.high_mwh))
        band[task.device_id] = max(low, task.low_mwh), min(high, task.high_mwh)
    started = perf_counter()
    commands, proofs = _segment(
        domain, _planning_ports(prepared.ports, headroom=args.headroom), original.initial,
        0, 4, report["request"]["solver"]["time_limit_seconds"], targets,
        regional_objective=ClusterIntervalObjective("loss", budget),
    )
    elapsed = perf_counter() - started
    candidate = cluster_finite_continuation(domain, 0, original.initial, tuple(commands), tuple(proofs))
    if verify_cluster_continuation(domain, candidate) != size:
        raise ValueError("incomplete startup certificate")
    results = {}
    for name, plan in (("original", original), ("candidate", candidate)):
        regional = []
        for region, actions in zip(domain.regions, zip(*plan.commands, strict=True), strict=True):
            score = _opening_loss_scorer(region, region.initial, 0, region.forecasts[0], size)
            regional.append(score(actions))
        results[name] = combine_objectives(regional).model_dump()
        print(name, results[name], flush=True)
    raw = candidate.model_dump_json().encode()
    with args.output.with_suffix(".plan.json").open("xb") as stream:
        stream.write(raw)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(dict(
            scope="certified_forecast_15s_midpoint_scoring_only", minutes=size, budget=budget,
            source_sha256=source_digest(), study_sha256=report["study_prefix_sha256"],
            service_sha256=sha256(args.report.read_bytes()).hexdigest(), plan_sha256=sha256(raw).hexdigest(),
            script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(), headroom=args.headroom,
            results=results, generation_seconds=elapsed,
        ), stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
