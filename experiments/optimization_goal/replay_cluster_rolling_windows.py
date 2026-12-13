"""Measure consecutive six-area rolling decisions from one frozen opening."""

import argparse
import json
from gzip import GzipFile
from hashlib import sha256
from itertools import islice
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.cluster_fleet import coordinate_fleet_window
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective
from oilfield_energy.modules.dispatch.highs import select_loss_voltage_options
from oilfield_energy.modules.dispatch.scip import solve_distributed_cluster_intervals
from oilfield_energy.modules.power_flow.api import metered_receiving_branches
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import DeviceState, MultiDeviceState
from oilfield_energy.modules.studies.contracts import ExternalCycle, SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    FleetClusterWindow,
    certify_cluster_finite_step,
    cluster_finite_continuation,
    combine_objectives,
    replay_cluster_safety,
    run_device_feedback,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterObjectiveMetrics,
    ClusterSafetyEvidence,
    ClusterSafetyStep,
    RegionalExecution,
)
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case, yanan_line_meter_points

from .replay_cluster_ac_bisection import CaptureComplete, absolute_metering_step, summarized_steps
from .replay_cluster_bridge import scoped_domain


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native_archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--windows", type=int, default=2)
    parser.add_argument("--budget", type=float, default=0.01845)
    parser.add_argument("--solver-seconds", type=float, default=60)
    args = parser.parse_args()

    experiment = sha256(Path(__file__).read_bytes()).hexdigest()
    frozen, profiles, prepared = prepare_yanan_objective_case(Path("artifacts/research-versions"), SecondInputPolicy())
    interval = prepared.ports[0].inputs.step_minutes
    start, stop = args.start, args.start + args.windows * interval
    if args.windows < 2 or start < 0 or start % interval or stop >= len(prepared.domain.regions[0].forecasts):
        parser.error("use at least two aligned windows and a following minute")
    with GzipFile(filename=args.native_archive, mode="rb") as stream:
        window = tuple(islice(stream, start, stop + 1))
    original = tuple(ClusterSafetyStep.model_validate_json(row) for row in window)
    if tuple(row.minute for row in original) != tuple(range(start, stop + 1)):
        raise ValueError("native archive does not cover the requested clock")

    studies = {name: profile.study for name, profile in profiles.profiles}
    regions = tuple(region.model_copy(update={"required_receiving_branches": metered_receiving_branches(
        region.network, identity.branch_ids,
        yanan_line_meter_points(region.region, studies[region.region].daily_power_factor_lines),
    )}) for region, identity in zip(prepared.domain.regions, prepared.identities, strict=True))
    if any(not region.required_receiving_branches for region in regions):
        raise ValueError("the assurance scope requires declared receiving lines in each region")
    full = prepared.domain.model_copy(update={"regions": regions})
    initial = tuple(point_box(state) for state in original[0].before)
    external: list[tuple[ExternalCycle, ...]] = []
    for row in original:
        current = absolute_metering_step(row, -start)
        samples = tuple(trace.external for trace in current.simulation if trace.external is not None)
        if row.observed != prepared.observe(row.minute) or tuple(t.external for t in row.simulation) != prepared.external(row.minute):
            raise ValueError(f"archived samples differ from frozen data at minute {row.minute}")
        external.append(samples)

    scope = scoped_domain(full, start, stop, initial)
    box, proofs = initial, []
    commands = tuple(row.commands for row in original)
    for minute, command in enumerate(commands):
        proof = certify_cluster_finite_step(scope, box, command, minute)
        box = proof.endpoints
        proofs.append(proof)
    retained = cluster_finite_continuation(scope, 0, initial, commands, tuple(proofs))
    controller = ClusterSafetyController(scope, build_finite_backup=lambda _: retained)
    objective = ClusterIntervalObjective("loss", args.budget)
    planning: list[dict[str, object]] = []

    def propose(offset: int, states: tuple[DeviceState, ...]) -> tuple[RegionalExecution, ...]:
        minute = start + offset
        started = perf_counter()
        try:
            targets: list[dict[str, float]] = []
            anchor = original[offset + interval].before
            for port, state in zip(prepared.ports, anchor, strict=True):
                if not isinstance(state, MultiDeviceState):
                    raise ValueError("the retained inventory must be identified per PCS")
                targets.append({key: state.storage_energy_mwh[key] for key in port.terminal_targets})
            candidates = coordinate_fleet_window(
                full, prepared.ports, states, minute, args.solver_seconds,
                stop_period=minute // interval + 1, terminal_targets=tuple(targets),
                objective=objective, solver=solve_distributed_cluster_intervals,
            )
        finally:
            planning.append({"minute": minute, "wall_seconds": perf_counter() - started})
        return tuple(candidate.model_copy(update={
            "time_minutes": tuple(t - start for t in candidate.time_minutes),
        }) for candidate in candidates)

    def window_status(result: FleetClusterWindow) -> None:
        planning[-1].update(status="certified" if result.regions else "unproven", reason=result.failure)
        print(f"Window {start + result.start_minute}: {planning[-1]['status']}", flush=True)

    def on_step(step: ClusterSafetyStep) -> None:
        if step.minute + 1 == stop - start:
            raise CaptureComplete

    try:
        run_device_feedback(
            controller.domain, update_minutes=interval, propose=propose,
            observe=lambda minute: original[minute].observed,
            external=external.__getitem__, on_window=window_status, on_step=on_step,
            controller=controller, scale_rejected_economic=objective,
            select_loss_options=select_loss_voltage_options,
        )
    except CaptureComplete:
        pass
    if len(controller.steps) != stop - start or controller.failure:
        raise ValueError(f"rolling execution lost requested coverage: {controller.failure}")

    archive = args.output.with_suffix(".safety.json")
    raw = controller.evidence().model_dump_json().encode("utf-8")
    with archive.open("xb") as stream:
        stream.write(raw)
    saved = ClusterSafetyEvidence.model_validate_json(archive.read_bytes())
    rows = summarized_steps(saved, studies, start, 0)
    replayed = replay_cluster_safety(saved)
    baseline = combine_objectives([meter_cluster_minute(row, regions, studies) for row in original[:-1]])
    actual = combine_objectives([ClusterObjectiveMetrics.model_validate(row["metrics"]) for row in rows])
    if source_digest() != frozen.code_sha256:
        raise ValueError("source changed during rolling verification")
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({
            "scope": "matched_six_area_consecutive_live_rolling_windows",
            "case_sha256": frozen.revision, "source_sha256": frozen.code_sha256,
            "experiment_sha256": experiment,
            "input_sha256": sha256(b"".join(window)).hexdigest(), "archive_sha256": sha256(raw).hexdigest(),
            "minutes": [start, stop], "budget_pu2": args.budget, "solver_seconds": args.solver_seconds,
            "planning": planning, "replayed_minutes": replayed, "rows": rows,
            "baseline": baseline.model_dump() if baseline else None,
            "actual": actual.model_dump() if actual else None,
        }, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"Independently replayed {replayed} rolling minutes", flush=True)


if __name__ == "__main__":
    main()
