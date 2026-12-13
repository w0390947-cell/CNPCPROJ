"""Exercise the ordinary purchase-energy workflow on a frozen regional window."""

import argparse
import json
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.single_fleet_input import verify_fleet_profile
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.workflows.research_case.contracts_inventory import (
    NetworkResearchCase,
    execution_region_id,
)
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--periods", type=int, default=2)
    parser.add_argument("--first-period", type=int, default=0, help="zero-based start in the frozen profile")
    parser.add_argument("--solver-seconds", nargs="+", type=int, default=[10, 25, 60])
    parser.add_argument("--disturbance-from", type=Path, help="original submission paired with the specified opening state")
    args = parser.parse_args()
    raw = args.case.read_bytes()
    case = NetworkResearchCase.model_validate_json(raw)
    study = case.fleet_profile
    start, stop = args.first_period, args.first_period + args.periods
    if study is None or len(case.network.regions) != 1 or not 0 <= start < stop <= study.periods:
        raise ValueError("requires one fleet profile and a window within its clock")
    if case.execution_events or case.device_command_events or case.storage_energy_events:
        raise ValueError("use a frozen case without task or command events for this window experiment")
    if start and study.storage:
        raise ValueError("a noninitial window requires a frozen case without storage or a captured entry inventory")
    region, = case.network.regions
    periods = args.periods
    selected = study.model_dump(mode="python")
    selected["start"] = study.start + timedelta(minutes=start * study.step_minutes)
    for field in ("p_load_mw", "q_load_mvar", "purchase_price"):
        selected[field] = selected[field][start:stop]
    for field in ("wind", "pv"):
        for device in selected[field]:
            device["available_mw"] = device["available_mw"][start:stop]
    study = type(study).model_validate(selected)
    verify_fleet_profile(study, region)

    disturbance = {}
    if args.disturbance_from is not None:
        original = json.loads(args.disturbance_from.read_bytes())["request"]
        if original["region"] != execution_region_id(region.id) or start or original["sample_step_seconds"] != 1:
            raise ValueError("disturbance must use the original opening, region and one-second clock")
        disturbance = {"disturbance": original["disturbance"]}
    request = ResearchSimulationRequest.model_validate({
        "name": "Yan'an regional purchase window", "scenario_type": "single_microgrid",
        "region": execution_region_id(region.id), "steps": periods,
        "storage_enabled": True, "sample_step_seconds": 1,
        **disturbance,
        "solver": {"single_objective": "purchased_energy", "single_solve_seconds": args.solver_seconds},
    })
    digest = sha256(raw).hexdigest()
    code = source_digest()
    scope = sha256(study.model_dump_json().encode("utf-8")).hexdigest()
    started = perf_counter()
    result = run_simulation(request, input_case=FleetProfile(study, region, scope))
    if source_digest() != code:
        raise ValueError("source changed during the run")
    execution = result.single_execution
    if execution is None or execution.input_record is None:
        raise ValueError("ordinary fleet run did not produce execution evidence")
    snapshot = json.loads(execution.input_record.input_snapshot_json)
    if snapshot["primal_start"]["rolling_objective"] != "feasibility":
        raise ValueError("ordinary purchase-energy rollout did not use the shared initialization rule")

    output = args.output
    archive = output.with_suffix(".result.json")
    encoded = result.model_dump_json().encode("utf-8")
    with archive.open("xb") as stream:
        stream.write(encoded)
    bill = result.execution_bill
    steps = execution.unified.steps if execution.unified is not None else ()
    continued = tuple(step.simulation for step in steps if step.simulation is not None)
    backup = execution.unified.domain.finite_backup if execution.unified is not None else None
    comparison = backup.purchase_comparison if backup is not None else None
    scope_field = "study_window_sha256" if start else "study_prefix_sha256"
    report = {
        "scope": "frozen_regional_window_same_purchase_policy" if start else "frozen_regional_prefix_same_purchase_policy",
        "region": region.id, "case_sha256": digest, scope_field: scope,
        "first_period": start, "periods": periods, "window_start": study.start.isoformat(),
        "source_sha256": code, "runtime": research_runtime(),
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "result_sha256": sha256(encoded).hexdigest(), "request": request.model_dump(mode="json"),
        "device_counts": {name: len(getattr(study, name)) for name in ("wind", "pv", "storage", "svg")},
        "rolling_start": snapshot["primal_start"]["rolling_objective"],
        "required_minutes": execution.total_minutes, "completed_minutes": execution.completed_minutes,
        "execution_status": execution.status, "reason": execution.reason,
        "bill": bill.model_dump(mode="json") if bill is not None else None,
        "finite_backup_purchase_comparison": comparison.model_dump(mode="json") if comparison is not None else None,
        "certified_native_intervals": sum(sum(trace.interval_certified) for trace in continued),
        "certified_minutes_with_external_samples": sum(trace.external is not None for trace in continued),
        "elapsed_seconds": perf_counter() - started,
    }
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"{region.id}: {execution.completed_minutes}/{execution.total_minutes} minutes, {execution.status}")
    return 0 if (
        execution.status == "passed"
        and execution.completed_minutes == execution.total_minutes
        and bill is not None and bill.metered_minutes == execution.total_minutes
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
