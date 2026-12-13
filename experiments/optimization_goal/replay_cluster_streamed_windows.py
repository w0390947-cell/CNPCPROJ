"""Execute and independently replay rolling six-area operation through a minute journal."""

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
from oilfield_energy.modules.resources.api import midpoint_state, point_box
from oilfield_energy.modules.resources.contracts import DeviceBox, DeviceState, MultiDeviceState, TubeCommand
from oilfield_energy.modules.studies.contracts import ExternalCycle, SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    FleetClusterWindow,
    NetworkCertificateCache,
    certify_cluster_finite_step,
    cluster_finite_continuation,
    combine_objectives,
    replay_cluster_safety,
    retained_voltage_budget,
    run_device_feedback,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterObjectiveMetrics,
    ClusterSafetyEvidence,
    ClusterSafetyStep,
    JointPathCertificate,
    RegionalExecution,
)
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case, yanan_line_meter_points

from .cluster_bridge_trace import ClusterBridgeTrace
from .replay_cluster_ac_bisection import CaptureComplete, absolute_metering_step
from .replay_cluster_bridge import scoped_domain


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native_archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--windows", type=int, required=True)
    budgets = parser.add_mutually_exclusive_group()
    budgets.add_argument("--budget", type=float, default=0.01845)
    budgets.add_argument("--retained-voltage", action="store_true",
                         help="Set this window's loss objective ceiling from its opening backup.")
    parser.add_argument("--solver-seconds", type=float, default=60)
    parser.add_argument("--loss-recovery-minutes", type=int, choices=range(1, 11))
    parser.add_argument("--group-native-ac", action="store_true")
    args = parser.parse_args()
    native_file = args.output.with_suffix(".native-steps.jsonl.gz")
    header_file = args.output.with_suffix(".continuation.json")
    incomplete_file = args.output.with_suffix(".incomplete.json")
    for path in (args.output, native_file, header_file, incomplete_file):
        if path.exists():
            raise FileExistsError(path)

    experiment = sha256(Path(__file__).read_bytes()).hexdigest()
    frozen, profiles, prepared = prepare_yanan_objective_case(Path("artifacts/research-versions"), SecondInputPolicy())
    interval = prepared.ports[0].inputs.step_minutes
    domain_minutes = len(prepared.domain.regions[0].forecasts)
    start, stop = args.start, args.start + args.windows * interval
    if args.windows < 1 or start < 0 or start % interval or stop > domain_minutes:
        parser.error("choose aligned windows within the frozen forecast")

    studies = {name: profile.study for name, profile in profiles.profiles}
    regions = prepared.domain.regions
    for region, identity in zip(regions, prepared.identities, strict=True):
        terminals = yanan_line_meter_points(region.region, studies[region.region].daily_power_factor_lines)
        expected = metered_receiving_branches(region.network, identity.branch_ids, terminals)
        if not expected or region.required_receiving_branches != expected:
            raise ValueError(f"ordinary receiving scope differs from the calibrated lines for {region.region}")
    policy = prepared.domain.policy
    if args.group_native_ac:
        policy = policy.model_copy(update={"group_native_ac": True})
    if args.loss_recovery_minutes is not None:
        policy = policy.model_copy(update={"loss_recovery_minutes": args.loss_recovery_minutes})
    full = prepared.domain.model_copy(update={"regions": regions, "policy": policy})

    commands: list[tuple[TubeCommand, ...]] = []
    baseline: list[ClusterObjectiveMetrics] = []
    initial: tuple[DeviceBox, ...] = ()
    input_digest = sha256()
    with GzipFile(filename=args.native_archive, mode="rb") as stream:
        for minute, raw in enumerate(islice(stream, start, min(stop + 1, domain_minutes)), start):
            input_digest.update(raw)
            record = ClusterSafetyStep.model_validate_json(raw)
            if (
                record.minute != minute
                or record.observed != prepared.observe(minute)
                or tuple(trace.external for trace in record.simulation) != prepared.external(minute)
            ):
                raise ValueError(f"frozen and recorded inputs differ at minute {minute}")
            if not initial:
                initial = tuple(point_box(state) for state in record.before)
                if not start and initial != tuple(point_box(region.initial) for region in regions):
                    raise ValueError("archived opening differs from the ordinary startup states")
            commands.append(record.commands)
            if minute < stop:
                baseline.append(meter_cluster_minute(record, regions, studies))
                if len(baseline) % (4 * interval) == 0:
                    print(f"Reference metered {len(baseline)}/{stop - start} minutes", flush=True)
    if len(baseline) != stop - start or len(commands) != min(stop + 1, domain_minutes) - start:
        raise ValueError("the retained command archive is incomplete")

    scope = scoped_domain(full, start, stop, initial)
    box = initial
    proofs: list[JointPathCertificate] = []
    network = NetworkCertificateCache(scope)
    for minute, command in enumerate(commands):
        proof = certify_cluster_finite_step(scope, box, command, minute, network_verifier=network)
        proofs.append(proof)
        box = proof.endpoints
        if (minute + 1) % (4 * interval) == 0:
            print(f"Retained forecast {minute + 1}/{len(commands)} minutes certified", flush=True)
    retained = cluster_finite_continuation(scope, 0, initial, tuple(commands), tuple(proofs))
    controller = ClusterSafetyController(scope, build_finite_backup=lambda _: retained)
    budget_source = "opening_retained_recovery" if args.retained_voltage else "absolute"
    objectives = {}

    def opening_objective(offset):
        budget = args.budget
        if args.retained_voltage:
            budget = retained_voltage_budget(
                controller.domain, controller.states, prepared.observe(start + offset),
                offset, controller.plan,
            )
        objectives[offset] = ClusterIntervalObjective("loss", budget)
        print(f"Minute {start + offset}: voltage budget {budget:.15g}", flush=True)
        return objectives[offset]

    planning: list[dict[str, object]] = []

    def propose(offset: int, states: tuple[DeviceState, ...]) -> tuple[RegionalExecution, ...]:
        minute = start + offset
        clock = perf_counter()
        try:
            targets = None
            if minute + interval < domain_minutes:
                targets_list: list[dict[str, float]] = []
                for port, ending in zip(prepared.ports, proofs[offset + interval - 1].endpoints, strict=True):
                    anchor = midpoint_state(ending)
                    if not isinstance(anchor, MultiDeviceState):
                        raise ValueError("the retained inventory must be identified per PCS")
                    targets_list.append({key: anchor.storage_energy_mwh[key] for key in port.terminal_targets})
                targets = tuple(targets_list)
            regional = coordinate_fleet_window(
                full, prepared.ports, states, minute, args.solver_seconds,
                stop_period=minute // interval + 1, terminal_targets=targets,
                objective=objectives[offset], solver=solve_distributed_cluster_intervals,
            )
        finally:
            planning.append({"minute": minute, "wall_seconds": perf_counter() - clock})
        return tuple(plan.model_copy(update={"time_minutes": tuple(t - start for t in plan.time_minutes)})
                     for plan in regional)

    def window_status(result: FleetClusterWindow) -> None:
        if not planning or planning[-1]["minute"] != start + result.start_minute:
            planning.append({"minute": start + result.start_minute, "wall_seconds": 0.0})
        planning[-1].update(status="certified" if result.regions else "unproven", reason=result.failure)
        planning[-1]["regional_solver_status"] = {r.region: r.solver_stop_reason for r in result.regions}
        print(json.dumps(planning[-1], ensure_ascii=False, allow_nan=False), flush=True)
        print(f"Window {start + result.start_minute}: {planning[-1]['status']}", flush=True)

    def external(minute: int) -> tuple[ExternalCycle, ...]:
        return tuple(series.model_copy(update={"start_second": minute * 60})
                     for series in prepared.external(start + minute))

    journal = ClusterBridgeTrace(native_file)
    metrics: list[ClusterObjectiveMetrics] = []
    counts = dict.fromkeys((region.region for region in regions), 0)
    receiving: dict[str, dict[int, float]] = {region.region: {} for region in regions}
    adopted: list[int] = []

    def on_step(record: ClusterSafetyStep) -> None:
        journal.append(record)
        if record.external_continuation != "certified":
            raise ValueError(f"native continuation unproven at minute {start + record.minute}: {record.external_failure}")
        for region, trace in zip(regions, record.simulation, strict=True):
            if len(trace.interval_certified) != 60 or not all(trace.interval_certified):
                raise ValueError(f"native physical interval unproven at {region.region}, minute {start + record.minute}")
            limits = trace.feeder_receiving_lower_mw or {}
            for index in region.required_receiving_branches:
                if index not in limits or limits[index] < 0:
                    raise ValueError(f"receiving branch {index} unproven at {region.region}, minute {start + record.minute}")
                previous = receiving[region.region].get(index, limits[index])
                receiving[region.region][index] = min(previous, limits[index])
            counts[region.region] += len(trace.interval_certified)
        metrics.append(meter_cluster_minute(absolute_metering_step(record, start), regions, studies))
        if record.source == "economic":
            adopted.append(start + record.minute)
        if len(metrics) % interval == 0:
            print(f"Executed and metered {len(metrics)}/{stop - start} minutes", flush=True)
        if record.minute + 1 == stop - start and stop < domain_minutes:
            raise CaptureComplete

    execution_failure = ""
    try:
        feedback = run_device_feedback(
            controller.domain, update_minutes=interval, propose=propose,
            observe=lambda minute: prepared.observe(start + minute), external=external,
            on_window=window_status, on_step=on_step, controller=controller,
            scale_rejected_economic=opening_objective, select_loss_options=select_loss_voltage_options,
            retain_steps=False,
        )
        execution_failure = feedback.safety.failure
    except CaptureComplete:
        pass
    except (ValueError, ArithmeticError) as error:
        execution_failure = str(error)

    header = controller.evidence().model_copy(update={"steps": ()}).model_dump_json().encode("utf-8")
    with header_file.open("xb") as stream:
        stream.write(header)
    try:
        if len(metrics) != stop - start or execution_failure or controller.failure:
            raise ValueError(
                f"rolling execution completed {len(metrics)}/{stop - start} minutes: "
                f"{execution_failure or controller.failure or 'ended before the requested boundary'}"
            )
        saved = ClusterSafetyEvidence.model_validate_json(header_file.read_bytes())
        with GzipFile(filename=native_file, mode="rb") as stream:
            replayed = replay_cluster_safety(
                saved, recorded_steps=(ClusterSafetyStep.model_validate_json(line) for line in stream)
            )
        if replayed != stop - start or source_digest() != frozen.code_sha256:
            raise ValueError("the streamed replay does not match the complete frozen trial")
    except (ValueError, ArithmeticError) as error:
        with incomplete_file.open("x", encoding="utf-8") as stream:
            json.dump({
                "scope": "incomplete_six_area_rolling_trial",
                "case_sha256": frozen.revision, "source_sha256": frozen.code_sha256,
                "experiment_sha256": experiment, "input_sha256": input_digest.hexdigest(),
                "minutes": [start, stop], "metered_minutes": len(metrics),
                "loss_recovery_minutes": policy.loss_recovery_minutes,
                "group_native_ac": policy.group_native_ac,
                "failure": str(error), "planning": planning,
                "continuation_sha256": sha256(header).hexdigest(),
                "native_archive": journal.manifest(),
            }, stream, ensure_ascii=False, indent=2, allow_nan=False)
        raise

    old, actual = combine_objectives(baseline), combine_objectives(metrics)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({
            "scope": "matched_six_area_rolling_windows_with_streamed_native_replay",
            "case_sha256": frozen.revision, "source_sha256": frozen.code_sha256,
            "experiment_sha256": experiment, "input_sha256": input_digest.hexdigest(),
            "minutes": [start, stop], "budget_pu2": None if args.retained_voltage else args.budget,
            "solver_seconds": args.solver_seconds, "budget_source": budget_source,
            "window_budget_pu2": {start + k: v.voltage_budget_pu2 for k,v in objectives.items()},
            "loss_recovery_minutes": policy.loss_recovery_minutes,
            "group_native_ac": policy.group_native_ac,
            "planning": planning, "economic_minutes": adopted, "certified_native_intervals_by_region": counts,
            "receiving_lower_mw_by_region": receiving, "continuation_sha256": sha256(header).hexdigest(),
            "native_archive": journal.manifest(), "replayed_minutes": replayed,
            "baseline": old.model_dump() if old else None, "actual": actual.model_dump() if actual else None,
        }, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"Independently replayed {replayed} original native minutes", flush=True)


if __name__ == "__main__":
    main()
