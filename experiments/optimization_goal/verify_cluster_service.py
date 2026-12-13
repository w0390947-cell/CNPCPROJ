"""Verify regional coordination through the ordinary service on a frozen opening window."""

import argparse
import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.workflows.cluster_execution.api import replay_cluster_safety
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence
from oilfield_energy.workflows.research_case.contracts_fleet import FleetNetworkObjective
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--periods", type=int, default=4)
    parser.add_argument("--seconds", type=int, default=25)
    parser.add_argument("--coordination", choices=("joint", "regional_offers"), default="regional_offers")
    parser.add_argument("--budget", type=float, default=0.01845)
    parser.add_argument("--restore-storage", action="store_true",
                        help="add equal-inventory terminal conditions to an unconstrained prefix")
    args = parser.parse_args()
    archive = args.output.with_suffix(".safety.json")
    if args.output.exists() or archive.exists():
        raise FileExistsError(args.output)
    frozen, full, prepared = prepare_yanan_objective_case(Path("artifacts/research-versions"), SecondInputPolicy())
    profiles = []
    inputs = sha256()
    for name, member in full.profiles:
        study = member.study
        if not 4 <= args.periods <= study.periods or member.storage_energy_events or member.device_command_events:
            raise ValueError("requires a frozen prefix without explicit deadline or command events")
        data = study.model_dump()
        for field in ("p_load_mw", "q_load_mvar", "purchase_price"):
            data[field] = data[field][:args.periods]
        for device in (*data["wind"], *data["pv"]):
            device["available_mw"] = device["available_mw"][:args.periods]
        if args.restore_storage:
            for device in data["storage"]:
                if device.get("terminal_mwh") is not None:
                    raise ValueError("refusing to replace a declared energy target")
                device["terminal_mwh"] = device["initial_mwh"]
            data["terminal_energy_tolerance_mwh"] = min(1e-6, study.terminal_energy_tolerance_mwh)
        prefix = type(study).model_validate(data)
        inputs.update(prefix.model_dump_json().encode())
        clipped = replace(member, study=prefix)
        if args.restore_storage:
            # An explicit empty event list disables legacy terminal targets.
            clipped = replace(clipped, storage_energy_events=None)
            if len(clipped.energy_events()) != len(prefix.storage):
                raise ValueError(f"missing inventory deadlines for {name}")
        profiles.append((name, clipped))
    objective = FleetNetworkObjective(
        voltage_budget_pu2=args.budget, coordination=args.coordination, loss_recovery_minutes=4,
        source=("Offline opening window with each PCS restored to opening energy"
                if args.restore_storage else "Offline opening window with the original storage terminal bands"),
    )
    scope = replace(full, profiles=tuple(profiles), network_objective=objective, revision=inputs.hexdigest())
    request = ResearchSimulationRequest.model_validate({
        "scenario_type": "cluster_coordination", "region": profiles[0][0], "steps": args.periods,
        "sample_step_seconds": 1, "storage_enabled": True, "solver": {"time_limit_seconds": args.seconds},
    })
    expected = {r.region: r.required_receiving_branches for r in prepared.domain.regions}
    if full.backup_mode != "finite_study" or len(expected) < 3 or not all(expected.values()):
        raise ValueError("missing finite study or calibrated receiving branches")
    print("Starting", args.coordination, expected, flush=True)
    started = perf_counter()
    result = run_simulation(request, input_case=scope)
    elapsed = perf_counter() - started
    execution = result.cluster_execution
    if execution is None or execution.safety is None or result.cluster_objectives is None:
        raise ValueError("missing execution evidence")
    raw = execution.safety.model_dump_json().encode()
    with archive.open("xb") as stream:
        stream.write(raw)
    saved = ClusterSafetyEvidence.model_validate_json(archive.read_bytes())
    if args.restore_storage:
        required = {(name, d.id, p.study.periods * p.study.step_minutes)
                    for name, p in profiles for d in p.study.storage}
        if not required or required != {(t.region, t.device_id, t.minute) for t in saved.domain.energy_targets}:
            raise ValueError("missing terminal inventory tasks")
    if args.restore_storage and not saved.failure:
        for (name, profile), first, last in zip(profiles, saved.steps[0].before, saved.steps[-1].after, strict=True):
            for pcs in profile.study.storage:
                if (
                    first.storage_energy_mwh[pcs.id] != pcs.initial_mwh
                    or abs(last.storage_energy_mwh[pcs.id] - pcs.initial_mwh) > profile.study.terminal_energy_tolerance_mwh
                ):
                    raise ValueError(f"inventory mismatch at {name} {pcs.id}")
    print("Recorded", len(saved.steps), saved.failure, flush=True)
    proved = replay_cluster_safety(saved) if saved.initial_continuation else 0
    lower = {name: {} for name in expected}
    if {r.region: r.required_receiving_branches for r in saved.domain.regions} != expected:
        raise ValueError("service changed the receiving scope")
    for step in saved.steps:
        for region, trace in zip(saved.domain.regions, step.simulation, strict=True):
            if len(trace.interval_certified) != 60 or not all(trace.interval_certified):
                raise ValueError("missing native interval")
            minima = lower[region.region]
            for index in expected[region.region]:
                value = (trace.feeder_receiving_lower_mw or {}).get(index)
                if value is None or value < 0:
                    raise ValueError("unproven receiving branch")
                minima[index] = min(minima.get(index, value), value)
    if source_digest() != frozen.code_sha256:
        raise ValueError("source changed during the experiment")
    report = {
        "source_sha256": frozen.code_sha256, "case_sha256": frozen.revision,
        "study_prefix_sha256": inputs.hexdigest(), "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "safety_sha256": sha256(raw).hexdigest(), "request": request.model_dump(mode="json"),
        "objective": objective.model_dump(), "policy": execution.policy.source, "seconds": elapsed,
        "outcomes": result.cluster_objectives.model_dump(), "replayed_minutes": proved,
        "receiving_minimum_mw": lower, "failure": saved.failure,
        "restore_storage": args.restore_storage,
        "windows": [row.model_dump(mode="json") for row in execution.rolling_updates],
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    minutes = args.periods * profiles[0][1].study.step_minutes
    if saved.failure or proved != minutes or result.cluster_objectives.metered_minutes != minutes:
        raise SystemExit("incomplete service trial")


if __name__ == "__main__":
    main()
