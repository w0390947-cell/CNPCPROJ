"""Diagnose a rejected loss backup against the archived service opening and deadlines."""

import argparse
import json
from hashlib import file_digest, sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.cluster_finite_plan import (
    _inventory_matched_ports,
    _planning_ports,
    _segment,
)
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    cluster_finite_continuation,
    combine_objectives,
    prefer_loss_schedule,
)
from oilfield_energy.workflows.cluster_execution.loss_recovery import _opening_loss_scorer
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .audit_cluster_service import rebuild_prefix
from .fixed_active_svg import read_backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=float, default=25)
    parser.add_argument("--headroom", type=float, default=0)
    args = parser.parse_args()
    raw = args.report.read_bytes()
    report = json.loads(raw)
    archive = args.report.with_suffix(".safety.json")
    with archive.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != report["safety_sha256"]:
            raise ValueError("wrong service archive")
    domain, retained = read_backup(archive)
    frozen, full, _ = prepare_yanan_objective_case(Path("artifacts/research-versions"), SecondInputPolicy())
    prepared, _ = rebuild_prefix(report, full)
    if frozen.revision != report["case_sha256"] or bind_cluster_domain(prepared.domain) != domain:
        raise ValueError("service opening differs")
    targets = {}
    for row in domain.energy_targets:
        bounds = targets.setdefault(row.minute, {}).setdefault(row.region, {})
        low, high = bounds.get(row.device_id, (row.low_mwh, row.high_mwh))
        bounds[row.device_id] = max(low, row.low_mwh), min(high, row.high_mwh)
    ports = _inventory_matched_ports(_planning_ports(prepared.ports, headroom=args.headroom), retained, targets)
    objective = ClusterIntervalObjective("loss", report["objective"]["voltage_budget_pu2"])
    count = len(ports[0].inputs.purchase_price)
    result = {"probe_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
              "report_sha256": sha256(raw).hexdigest(), "source_sha256": source_digest(),
              "targets": targets, "solver_seconds": args.seconds, "headroom": args.headroom}
    start = perf_counter()
    try:
        commands, steps = _segment(
            domain, ports, retained.initial, 0, count, args.seconds, targets, regional_objective=objective,
        )
        candidate = cluster_finite_continuation(domain, 0, retained.initial, tuple(commands), tuple(steps))
        for key, plan in [("original", retained), ("candidate", candidate)]:
            metrics = combine_objectives([
                _opening_loss_scorer(region, region.initial, 0, region.forecasts[0], len(commands))(actions)
                for region, actions in zip(domain.regions, zip(*plan.commands, strict=True), strict=True)
            ])
            result[key] = metrics.model_dump()
        result["preferred"] = prefer_loss_schedule(
            domain, retained, candidate, objective.voltage_budget_pu2,
        ) is candidate
    except ValueError as error:
        result["rejected"] = str(error)
        result["cause"] = str(error.__cause__)
    result["elapsed"] = perf_counter() - start
    with args.output.open("x", encoding="utf8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2, allow_nan=False)
    print({key: value for key, value in result.items() if key not in ("targets",)})


if __name__ == "__main__":
    main()
