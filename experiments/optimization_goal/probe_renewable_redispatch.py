"""Check local wind/PV changes with the original storage and network evidence."""

import argparse
import json
from collections.abc import Callable
from dataclasses import asdict, replace
from fractions import Fraction
from hashlib import sha256
from inspect import getfile
from importlib.metadata import version
from math import fsum
from pathlib import Path
from typing import TypedDict

from oilfield_energy.bootstrap.adapters.single_fleet_execution import display_forecast
from oilfield_energy.bootstrap.adapters.single_fleet_input import prepare_interval_profile
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower
from oilfield_energy.modules.dispatch.highs import solve_feeder_redispatch
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import point_box, propagate_device_command
from oilfield_energy.modules.resources.contracts import DeviceState, MultiDeviceState, TubeCommand
from oilfield_energy.modules.studies.api import generate_external_cycle, simulate_execution_path
from oilfield_energy.modules.studies.contracts import ExternalCycle, SecondInputPolicy
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import (
    audit_finite_forecast,
    device_model_at,
    meter_external_minute,
)
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

from .renewable_redispatch import matches_reference_state, redispatch_renewable_window
from .replay_single_linear import downstream_buses, minimum_net_demand


class NativeWindowEvidence(TypedDict):
    intervals: int
    minimum_root_receiving_mw: dict[int, float]
    receiving_certified: bool
    interventions: int
    purchased_mwh: float
    total_cost_cny: float


def _audit_window_forecast(
    domain: UnifiedDomain,
    start: int,
    commands: tuple[TubeCommand, ...],
    initial: DeviceState,
    roots: tuple[int, ...],
) -> dict[str, object]:
    backup = domain.finite_backup
    protected = domain.protected_energy_schedule
    stop = start + len(commands)
    if (
        backup is None
        or protected is None
        or stop + 1 >= len(domain.forecasts)
        or domain.forecasts[stop].loads != domain.forecasts[stop + 1].loads
        or domain.forecasts[stop].generation != domain.forecasts[stop + 1].generation
    ):
        raise ValueError("forecast audit needs an original guard minute with unchanged loads")
    tasks = tuple(
        task.model_copy(update={"deadline_step": task.deadline_step - start})
        for task in domain.energy_tasks
        if start < task.deadline_step <= stop + 1
    )
    guarded = domain.model_copy(
        update={
            "forecasts": domain.forecasts[start : stop + 1],
            "load_changes": domain.load_changes[start : stop + 1],
            "energy_task": tasks[0] if tasks else None,
            "additional_energy_tasks": tasks[1:],
            "command_energy_schedule": None,
            "opening_renewable_availability": domain.opening_renewable_availability
            if start == 0
            else {},
            "finite_backup": backup.model_copy(
                update={
                    "commands": (*commands, backup.commands[stop]),
                    "checkpoints": tuple(
                        replace(row, minute=row.minute - start)
                        for row in protected.checkpoints
                        if start < row.minute <= stop + 1
                    ),
                }
            ),
        }
    )
    result = audit_finite_forecast(guarded, point_box(initial), roots)
    return {
        "minutes_including_guard": result.minutes,
        "receiving": [asdict(row) for row in result.receiving],
        "certified_receiving": all(row.unproven_minutes == 0 for row in result.receiving),
    }


def _replay(
    domain: UnifiedDomain,
    start: int,
    commands: tuple[TubeCommand, ...],
    initial: DeviceState,
    roots: tuple[int, ...],
    external: Callable[[int], ExternalCycle],
) -> tuple[DeviceState, NativeWindowEvidence]:
    rates = domain.economic_rates
    if rates is None:
        raise ValueError("redispatch replay needs the original economic rates")
    network = domain.network
    positions = tuple(network.buses.index(resource.bus) for resource in domain.devices.resources)
    subtrees = downstream_buses(network)
    devices = {i: tuple(j for j, p in enumerate(positions) if p in subtrees[i]) for i in roots}
    minimum: dict[int, Fraction] = {}
    state = initial
    interval_count = interventions = 0
    purchases: list[float] = []
    costs: list[float] = []
    protected = domain.protected_energy_schedule
    for minute, command in enumerate(commands, start=start):
        cycle = external(minute)
        model = device_model_at(domain, minute)
        opening = cycle.samples[0]
        trace = simulate_execution_path(
            model,
            state,
            command,
            network,
            tuple(PowerInterval(low=p, high=p) for p in opening.load_p_mw),
            tuple(PowerInterval(low=q, high=q) for q in opening.load_q_mvar),
            start_seconds=minute * 60,
            context_id=domain.context_id,
            external=cycle,
        )
        if len(trace.interval_certified) != 60 or not all(trace.interval_certified):
            raise ValueError(f"minute {minute} native AC evidence unavailable: {trace.failure}")
        interval_count += len(trace.interval_certified)
        interventions += len(trace.device.interventions)
        for i in roots:
            bound = minimum_net_demand(trace, subtrees[i], devices[i])
            minimum[i] = min(minimum.get(i, bound), bound)
        charge = meter_external_minute(
            network,
            model,
            cycle,
            trace.device,
            domain.economic_prices_cny_per_mwh[minute],
            rates.storage_throughput_cny_per_mwh,
        )
        purchases.append(charge.purchased_mwh)
        costs.append(charge.total_cny)
        state = trace.device.samples[-1].state
        if protected is not None:
            protected.check_energy(minute + 1, point_box(state))
        for task in domain.energy_tasks:
            if task.deadline_step == minute + 1:
                energy = task.measured_energy(state)
                if not task.energy_mwh.low <= energy <= task.energy_mwh.high:
                    raise ValueError(
                        f"minute {minute} violates protected energy task {task.task_id}"
                    )
    return state, {
        "intervals": interval_count,
        "minimum_root_receiving_mw": {i: lower(value) for i, value in minimum.items()},
        "receiving_certified": all(value >= 0 for value in minimum.values()),
        "interventions": interventions,
        "purchased_mwh": fsum(purchases),
        "total_cost_cny": fsum(costs),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--window", type=int, nargs=2, action="append", required=True)
    parser.add_argument("--receiving-margin-mw", type=float, default=0.004)
    parser.add_argument("--solver-seconds", type=float, default=10)
    parser.add_argument("--allow-redistribution", action="store_true")
    parser.add_argument(
        "--allow-storage-redistribution",
        action="store_true",
        help="optimize PCS active power within its existing sign and inventory limits",
    )
    phase = parser.add_mutually_exclusive_group()
    phase.add_argument("--screen-only", action="store_true")
    phase.add_argument("--forecast-only", action="store_true")
    args = parser.parse_args()
    requested_windows: list[list[int]] = args.window
    code_sha256 = source_digest()
    experiment_sha256 = sha256(Path(__file__).read_bytes()).hexdigest()
    planner_sha256 = sha256(
        Path(__file__).with_name("renewable_redispatch.py").read_bytes()
    ).hexdigest()
    plan_raw = args.plan.read_bytes()
    case_raw = (args.matched_case / "case.json").read_bytes()
    request_raw = (args.matched_case / "submission.json").read_bytes()
    frozen = json.loads(plan_raw)
    request = json.loads(request_raw)
    case = NetworkResearchCase.model_validate_json(case_raw)
    domain = UnifiedDomain.model_validate(frozen["domain"])
    state: DeviceState = MultiDeviceState.model_validate(frozen["initial"])
    backup = domain.finite_backup
    study = case.fleet_profile
    if (
        backup is None
        or study is None
        or len(case.network.regions) != 1
        or case.device_command_events
        or request["expected_revision"] != frozen["frozen_revision"]
        or any(
            not 0 <= start < stop < len(backup.commands) - 1 for start, stop in requested_windows
        )
    ):
        parser.error("redispatch requires original windows inside a matching finite plan")
    region = case.network.regions[0]
    events = profile_energy_events(study, region.id, case.storage_energy_events)
    profile = FleetProfile(
        study, region, request["expected_revision"], None, case.execution_events, events
    )
    _, ports, identity = prepare_interval_profile(study, region, energy_events=events)
    network = domain.network
    if network != ports.domain.network:
        parser.error("the plan network differs from the matched case")
    published = display_forecast(profile, network.buses)
    availability = {row.id: row.available_mw for row in ports.inputs.renewables}
    policy = SecondInputPolicy(
        step_seconds=request["request"]["sample_step_seconds"], **request["request"]["disturbance"]
    )
    if policy.step_seconds != 1:
        parser.error("the replay requires the original one-second clock")

    def external(minute: int) -> ExternalCycle:
        return generate_external_cycle(
            published,
            domain.devices,
            network.buses,
            minute,
            policy=policy,
            availability_by_id=availability,
            execution_events=case.execution_events,
            hold_baseline=True,
            record_closing_load=True,
        )

    reference: list[DeviceState] = [state]
    for minute, command in enumerate(backup.commands[: max(stop for _, stop in requested_windows)]):
        state = propagate_device_command(device_model_at(domain, minute), state, command)
        reference.append(state)
    roots = tuple(i for i, branch in enumerate(network.branches) if branch.parent == network.slack)
    records: list[dict[str, object]] = []
    for start, stop in requested_windows:
        baseline = backup.commands[start:stop]
        initial = reference[start]
        windows = tuple(reference[start : stop + 1])
        record: dict[str, object] = {"window": [start, stop]}
        records.append(record)
        selected: tuple[TubeCommand, ...] | None = None
        try:
            proposed, estimated_gain = redispatch_renewable_window(
                domain,
                start,
                baseline,
                windows,
                receiving_margin_mw=args.receiving_margin_mw,
                solver_seconds=args.solver_seconds,
                allow_redistribution=args.allow_redistribution,
                allow_storage_redistribution=args.allow_storage_redistribution,
            )
            if args.allow_storage_redistribution:
                record["estimated_lossless_purchase_reduction_mwh"] = estimated_gain
            else:
                record["estimated_additional_production_mwh"] = estimated_gain
            record["changed_minutes"] = sum(a != b for a, b in zip(baseline, proposed, strict=True))
            if args.screen_only:
                continue
            forecast = _audit_window_forecast(domain, start, proposed, initial, roots)
            record["candidate_forecast"] = forecast
            if args.forecast_only:
                print(json.dumps(record, allow_nan=False), flush=True)
                if forecast["certified_receiving"] is True and estimated_gain > 0:
                    record["forecast_candidate_commands"] = [
                        command.model_dump(mode="json") for command in proposed
                    ]
                continue
            before, original = _replay(domain, start, baseline, initial, roots, external)
            record["baseline_execution"] = original
            after, replayed = _replay(domain, start, proposed, initial, roots, external)
            record["candidate_execution"] = replayed
            terminal_matches = matches_reference_state(after, before)
            record["terminal_matches"] = terminal_matches
            reduction = original["purchased_mwh"] - replayed["purchased_mwh"]
            record["purchased_mwh_reduction"] = reduction
            if (
                forecast["certified_receiving"] is True
                and replayed["receiving_certified"]
                and terminal_matches
                and reduction > 0
            ):
                selected = proposed
        except ValueError as error:
            record["failure"] = str(error)
        record["selected"] = selected is not None
        print(json.dumps(record, allow_nan=False), flush=True)
        if selected is not None:
            record["candidate_commands"] = tuple(row.model_dump(mode="json") for row in selected)

    scope = "matched_short_window_open_loop_redispatch"
    if args.screen_only:
        scope = "forecast_redispatch_screen"
    elif args.forecast_only:
        scope = "certified_forecast_window_redispatch"
    result = {
        "scope": scope,
        "plan_sha256": sha256(plan_raw).hexdigest(),
        "case_sha256": sha256(case_raw).hexdigest(),
        "request_sha256": sha256(request_raw).hexdigest(),
        "code_sha256": code_sha256,
        "experiment_sha256": experiment_sha256,
        "planner_sha256": planner_sha256,
        "dispatch_adapter_sha256": sha256(Path(getfile(solve_feeder_redispatch)).read_bytes()).hexdigest(),
        "scipy_version": version("scipy"),
        "solver_seconds": args.solver_seconds,
        "allow_redistribution": args.allow_redistribution,
        "allow_storage_redistribution": args.allow_storage_redistribution,
        "receiving_margin_mw": args.receiving_margin_mw,
        "root_branch_ids": {i: identity.branch_ids[i] for i in roots},
        "windows": records,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
