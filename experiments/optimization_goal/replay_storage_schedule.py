"""Screen relaxed slot storage targets with the original continuous device limits."""

import argparse
import json
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.single_fleet_input import (
    prepare_interval_profile,
)
from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.control.api import held_energy_return_commands, track_storage_active_endpoints
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    point_box,
    propagate_device_command,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase


def replay(
    model: MultiDeviceModel,
    initial: MultiDeviceState,
    targets: dict[str, list[float]],
    slot_minutes: int,
    margin_mwh: float,
    *,
    brake_at_turning_points: bool = False,
    terminal_recovery_minutes: int | None = None,
) -> dict[str, object]:
    limits = {storage.resource_id: storage.energy_mwh for storage in model.storages}
    if targets.keys() != limits.keys() or any(
        2 * margin_mwh >= band.high - band.low for band in limits.values()
    ):
        raise ValueError("slot targets or inventory margin differ from the installed storage")
    slots = tuple(zip(*targets.values(), strict=True))
    recovery = slot_minutes if terminal_recovery_minutes is None else terminal_recovery_minutes
    if not slot_minutes <= recovery <= len(slots) * slot_minutes or recovery % slot_minutes:
        raise ValueError("terminal recovery must span whole slots within the study")
    recovery_start = len(slots) - recovery // slot_minutes
    state = initial
    max_end_error = 0.0
    first_failure: dict[str, object] | None = None
    certified_commands: list[tuple[float, ...]] = []
    braking_boundaries = 0
    for slot in range(recovery_start + 1):
        terminal = slot == recovery_start
        desired = slots[-1] if terminal else slots[slot]
        holding_minutes = recovery if terminal else slot_minutes
        goals: dict[str, Interval] = {}
        for key, target in zip(targets, desired, strict=True):
            limit = limits[key]
            if not limit.contains(target):
                raise ValueError(f"slot target outside rated inventory for {key}")
            if not terminal:
                target = min(limit.high - margin_mwh, max(limit.low + margin_mwh, target))
            goals[key] = Interval(low=target, high=target)
        hold = TubeCommand(p_mw=state.p_mw, q_mvar=state.q_mvar)
        braking: set[str] = set()
        if brake_at_turning_points and not terminal:
            next_slot = slots[-1] if slot + 1 == recovery_start else slots[slot + 1]
            for key, next_target in zip(targets, next_slot, strict=True):
                if slot + 1 < recovery_start:
                    limit = limits[key]
                    next_target = min(
                        limit.high - margin_mwh,
                        max(limit.low + margin_mwh, next_target),
                    )
                arrival = goals[key].low - state.storage_energy_mwh[key]
                departure = next_target - goals[key].low
                if arrival != 0 and arrival * departure <= 0:
                    braking.add(key)
        braking_boundaries += len(braking)
        commands = held_energy_return_commands(
            model,
            state,
            (hold,) * holding_minutes,
            goals,
            brake_at_boundary=frozenset(braking),
        )
        for minute, command in enumerate(commands):
            if first_failure is None:
                try:
                    certify_device_transition(model, point_box(state), command)
                except ValueError as error:
                    first_failure = {
                        "minute": slot * slot_minutes + minute + 1,
                        "reason": str(error),
                    }
                else:
                    certified_commands.append(command.p_mw)
            # Retain the nominal propagation after a rejection as diagnostic evidence.
            state = propagate_device_command(model, state, command)
            if (minute + 1) % slot_minutes == 0:
                if minute + 1 == holding_minutes:
                    comparison = tuple(target.low for target in goals.values())
                else:
                    comparison = slots[slot + minute // slot_minutes]
                max_end_error = max(
                    max_end_error,
                    max(
                        abs(state.storage_energy_mwh[key] - target)
                        for key, target in zip(targets, comparison, strict=True)
                    ),
                )
    return {
        "margin_mwh": margin_mwh,
        "braking_boundaries": braking_boundaries,
        "terminal_recovery_minutes": recovery,
        "first_uncertified_minute": first_failure,
        "maximum_slot_end_error_mwh": max_end_error,
        "nominal_terminal_mwh": state.storage_energy_mwh,
        "certified_active_commands_mw": {
            resource.resource_id: [command[i] for command in certified_commands]
            for i, resource in enumerate(model.resources)
        }
        if first_failure is None
        else None,
    }


def replay_active_endpoints(
    model: MultiDeviceModel,
    initial: MultiDeviceState,
    targets: dict[str, tuple[float, ...]],
    terminal_mwh: dict[str, float],
    recovery_minutes: int,
) -> dict[str, object]:
    tracked = track_storage_active_endpoints(model, initial, targets, terminal_mwh, recovery_minutes)
    return {
        "terminal_recovery_minutes": tracked.recovery_minutes,
        "maximum_prefix_endpoint_error_mw": tracked.maximum_prefix_error_mw,
        "first_uncertified_minute": asdict(tracked.failure) if tracked.failure else None,
        "nominal_terminal_mwh": tracked.terminal_mwh,
        "certified_active_commands_mw": {
            key: list(row) for key, row in tracked.commands_mw.items()
        }
        if tracked.commands_mw is not None
        else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("storage_schedule", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--margin-mwh", nargs="+", type=float, default=(0.0, 0.005, 0.03, 0.08))
    parser.add_argument("--firm-availability-schedule", action="store_true")
    parser.add_argument("--brake-at-turning-points", action="store_true")
    parser.add_argument(
        "--track-planned-endpoints",
        action="store_true",
        help="replay minute endpoint power and restore the matched terminal energy",
    )
    parser.add_argument("--terminal-recovery-minutes", type=int)
    args = parser.parse_args()
    if not all(0 <= margin < float("inf") for margin in args.margin_mwh):
        parser.error("storage margin must be finite and nonnegative")
    frozen = (args.matched_case / "case.json").read_bytes()
    opening = (args.matched_case / "context.json").read_bytes()
    raw_schedule = args.storage_schedule.read_bytes()
    case = NetworkResearchCase.model_validate_json(frozen)
    context = json.loads(opening)
    record = json.loads(raw_schedule)[0]
    study = case.fleet_profile
    if (
        study is None
        or len(case.network.regions) != 1
        or record["region"] != case.network.regions[0].id.upper()
        or record["relaxed_storage_slot_minutes"] != study.step_minutes
        or record["baseline_result_sha256"] != context["archive_run_sha256"]
    ):
        raise ValueError("storage schedule differs from the frozen input or clock")
    _, ports, _ = prepare_interval_profile(study, case.network.regions[0])
    devices = ports.domain.devices
    if not isinstance(devices, MultiDeviceModel):
        raise ValueError("storage replay requires individual devices")
    axes = tuple(resource for resource in devices.resources if resource.kind == "storage")
    model = devices.model_copy(update={"resources": axes})
    keys = tuple(resource.resource_id for resource in axes)
    initial = MultiDeviceState(
        p_mw=tuple(context["initial_execution_p_mw"][key] for key in keys),
        q_mvar=tuple(context["initial_execution_q_mvar"][key] for key in keys),
        storage_energy_mwh=context["initial_storage_mwh"],
    )
    if args.track_planned_endpoints:
        if args.firm_availability_schedule or args.brake_at_turning_points:
            parser.error("endpoint tracking already specifies the planned storage power")
        if record["context_sha256"] != sha256(opening).hexdigest():
            raise ValueError("endpoint plan belongs to another frozen opening")
        endpoints = {
            key: tuple(values)
            for row in record["branches"].values()
            for key, values in row["storage_endpoint_mw"].items()
        }
        if any(len(values) != study.periods * study.step_minutes for values in endpoints.values()):
            raise ValueError("endpoint schedule does not cover the frozen minute clock")
        slot_minutes = 1
        results = [
            replay_active_endpoints(
                model,
                initial,
                endpoints,
                context["terminal_storage_mwh"],
                5 if args.terminal_recovery_minutes is None else args.terminal_recovery_minutes,
            )
        ]
    else:
        schedule = (
            record["fixed_storage_bounds"]["firm_flexible_storage"]
            if args.firm_availability_schedule
            else record
        )
        slot_minutes: int = schedule.get("relaxed_storage_slot_minutes", study.step_minutes)
        if type(slot_minutes) is not int or slot_minutes <= 0 or study.step_minutes % slot_minutes:
            raise ValueError("storage candidate slots must divide the frozen profile interval")
        slots = study.periods * (study.step_minutes // slot_minutes)
        targets = {key: schedule["relaxed_storage_schedule"][key]["end_energy_mwh"] for key in keys}
        if any(len(targets[key]) != slots for key in keys):
            raise ValueError("storage schedule does not cover the frozen slots")
        results = [
            replay(
                model,
                initial,
                targets,
                slot_minutes,
                margin,
                brake_at_turning_points=args.brake_at_turning_points,
                terminal_recovery_minutes=args.terminal_recovery_minutes,
            )
            for margin in args.margin_mwh
        ]
    response = {
        "matched_case_sha256": sha256(frozen).hexdigest(),
        "opening_sha256": sha256(opening).hexdigest(),
        "storage_schedule_sha256": sha256(raw_schedule).hexdigest(),
        "schedule_basis": "planned_endpoints"
        if args.track_planned_endpoints
        else ("firm_availability" if args.firm_availability_schedule else "native_availability"),
        "scope": "storage_only",
        "schedule_slot_minutes": slot_minutes,
        "results": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(response, stream, indent=2, allow_nan=False)
    summaries = [
        {key: value for key, value in result.items() if key != "certified_active_commands_mw"}
        for result in results
    ]
    print(json.dumps(summaries, indent=2, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
