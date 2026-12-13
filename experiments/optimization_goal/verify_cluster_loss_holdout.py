"""Compare two recovery horizons on a frozen cluster window outside the tuning window."""

import argparse
import json
from gzip import GzipFile
from hashlib import sha256
from itertools import islice
from math import fsum
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.cluster_fleet import coordinate_fleet_window
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import (
    ClusterIntervalObjective,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.dispatch.scip import solve_distributed_cluster_intervals
from oilfield_energy.modules.power_flow.api import metered_receiving_branches
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    certify_cluster_finite_step,
    cluster_finite_continuation,
    project_cluster_endpoints,
    replay_cluster_safety,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterSafetyEvidence,
    ClusterSafetyStep,
)
from tools.measure_yanan_cluster_objectives import (
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)

from .replay_cluster_ac_bisection import (
    absolute_metering_step,
    replay_window,
    summarized_steps,
)
from .replay_cluster_bridge import scoped_domain


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native_archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--minute", type=int, required=True)
    parser.add_argument("--budget", type=float, default=0.01845)
    parser.add_argument("--solver-seconds", type=float, default=25)
    parser.add_argument("--planning-objective", choices=("loss", "voltage"), default="loss")
    args = parser.parse_args()
    if args.minute < 2 or args.minute % 15:
        parser.error("the proposal must start at a 15-minute planning boundary")
    start, stop = args.minute - 2, args.minute + 4
    with GzipFile(filename=args.native_archive, mode="rb") as raw:
        window = tuple(islice(raw, start, stop + 1))
    records = tuple(ClusterSafetyStep.model_validate_json(row) for row in window)
    if tuple(step.minute for step in records) != tuple(range(start, stop + 1)):
        raise ValueError("archive does not cover the requested execution and continuation clock")

    frozen, profiles, prepared = prepare_yanan_objective_case(args.catalog, SecondInputPolicy())
    studies = {name: profile.study for name, profile in profiles.profiles}
    full_domain = prepared.domain.model_copy(update={"regions": tuple(
        region.model_copy(update={"required_receiving_branches": metered_receiving_branches(
            region.network, identity.branch_ids,
            yanan_line_meter_points(region.region, studies[region.region].daily_power_factor_lines),
        )})
        for region, identity in zip(prepared.domain.regions, prepared.identities, strict=True)
    )})
    if any(not region.required_receiving_branches for region in full_domain.regions):
        raise ValueError("holdout requires a declared receiving terminal for each member")
    for row in records:
        if row.observed != prepared.observe(row.minute) or tuple(t.external for t in row.simulation) != prepared.external(row.minute):
            raise ValueError("native archive differs from the frozen observations or samples")
    scored_index = args.minute - start
    limits = {r.region: r.required_receiving_branches for r in full_domain.regions}
    initial = tuple(map(point_box, records[0].before))
    domain = scoped_domain(full_domain, start, stop, initial)
    commands = tuple(row.commands for row in records)
    proofs = []
    box = initial
    for minute, command in enumerate(commands):
        proof = certify_cluster_finite_step(domain, box, command, minute)
        proofs.append(proof)
        box = proof.endpoints
    continuation = cluster_finite_continuation(domain, 0, initial, commands, tuple(proofs))
    captured = ClusterSafetyEvidence(
        domain=domain, initial_continuation=continuation,
        steps=tuple(absolute_metering_step(row, -start) for row in records[:-1]),
    )

    planning: dict[str, object]
    planning_started = perf_counter()
    objective = (
        ClusterIntervalObjective("voltage") if args.planning_objective == "voltage"
        else ClusterIntervalObjective("loss", args.budget)
    )
    try:
        plans = coordinate_fleet_window(
            full_domain, prepared.ports, records[scored_index].before, args.minute, args.solver_seconds,
            stop_period=args.minute // 15 + 1,
            objective=objective,
            solver=solve_distributed_cluster_intervals,
        )
        targets = tuple(TubeCommand(
            p_mw=tuple(plan.resource_p_mw[r.resource_id][0] for r in region.devices.resources),
            q_mvar=tuple(plan.resource_q_mvar[r.resource_id][0] for r in region.devices.resources),
        ) for region, plan in zip(full_domain.regions, plans, strict=True))
        projected = project_cluster_endpoints(full_domain, records[scored_index].before, args.minute, targets)
        proposal = tuple(
            plan.nominal_commands[0] if plan.nominal_commands else command
            for plan, command in zip(plans, projected, strict=True)
        )
        planning = {"status": "certified", "proposed_commands": [command.model_dump() for command in proposal]}
    except UncertifiedIntervalPlan as error:
        proposal = None
        planning = {"status": "unproven", "reason": str(error)}
    planning["elapsed_seconds"] = perf_counter() - planning_started
    planning["objective"] = args.planning_objective
    print(f"Planning {planning['status']} at minute {args.minute}", flush=True)

    results = []
    for horizon in (2, 4):
        # Replay the fixed backup when the ordinary planner produces no candidate.
        evidence = replay_window(captured, proposal, scored_index, 3, args.budget, loss_recovery_minutes=horizon)
        filename = args.output.with_suffix(f".horizon-{horizon}.safety.json")
        evidence_bytes = evidence.model_dump_json().encode("utf-8")
        with filename.open("xb") as target:
            target.write(evidence_bytes)
        saved = ClusterSafetyEvidence.model_validate_json(filename.read_bytes())
        rows = summarized_steps(saved, studies, start, scored_index)
        results.append({
            "loss_recovery_minutes": horizon, "archive_sha256": sha256(evidence_bytes).hexdigest(),
            "replayed_minutes": replay_cluster_safety(saved), "rows": rows,
            "active_loss_mwh": fsum(row["metrics"]["active_loss_mwh"] for row in rows),
        })
        print(f"Horizon {horizon} verified: {[row['source'] for row in rows]}", flush=True)
    if source_digest() != frozen.code_sha256:
        raise ValueError("source changed during the holdout verification")
    with args.output.open("x", encoding="utf-8") as target:
        json.dump({
            "scope": "yanan_holdout_with_matched_opening_and_native_samples",
            "case_sha256": frozen.revision, "source_sha256": frozen.code_sha256, "runtime": frozen.runtime_versions,
            "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "input_window_sha256": sha256(b"".join(window)).hexdigest(), "budget_pu2": args.budget,
            "solver_seconds": args.solver_seconds,
            "window": [start, stop], "proposal_minute": args.minute, "required_receiving": limits,
            "planning": planning, "results": results,
        }, target, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
