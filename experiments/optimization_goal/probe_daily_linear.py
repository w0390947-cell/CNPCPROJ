"""Locate the first linear-backup rejection with a simulated reference failure."""

import argparse
import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from hashlib import sha256
from itertools import combinations
from math import isfinite
from pathlib import Path
from time import monotonic
from typing import Concatenate, NoReturn, ParamSpec, TypeVar
from unittest.mock import patch

from oilfield_energy.bootstrap.adapters import single_fleet_execution, single_interval
from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.single_fleet_input import (
    prepare_interval_profile,
)
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower
from oilfield_energy.kernel.observability import ExecutionObserver
from oilfield_energy.modules.dispatch.contracts import (
    LinearDispatchInput,
    StorageEnergyCheckpoint,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.dispatch.highs import HighsLinearModel
from oilfield_energy.modules.resources.contracts import (
    DeviceState,
    MultiDeviceState,
    TubeCommand,
)
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.contracts import ProgressUpdate
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import (
    anticipated_incomer_floors as anticipated_incomer_floors,
    build_linear_finite_backup,
)
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain, UnifiedExecution

from .replay_single_linear import (
    downstream_buses,
    load_switch_incomer_floors,
    minimum_net_demand,
)

P = ParamSpec("P")
R = TypeVar("R")


class ForecastCaptured(Exception):
    """Stop the isolated study after archiving the certified forecast."""


def observe_feedback(
    original: Callable[Concatenate[UnifiedDomain, DeviceState, P], R],
    archive: Callable[[UnifiedDomain, DeviceState], None],
) -> Callable[Concatenate[UnifiedDomain, DeviceState, P], R]:
    def observed(
        domain: UnifiedDomain,
        initial: DeviceState,
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        archive(domain, initial)
        return original(domain, initial, *args, **kwargs)

    return observed


def native_incomer_evidence(
    execution: UnifiedExecution, branches: Mapping[int, str]
) -> dict[str, object]:
    """Summarize certified native intervals and their receiving-power lower bounds."""
    domain = execution.domain
    subtrees = downstream_buses(domain.network)
    resource_buses = tuple(
        domain.network.buses.index(resource.bus) for resource in domain.devices.resources
    )
    devices = {
        branch: tuple(i for i, bus in enumerate(resource_buses) if bus in subtrees[branch])
        for branch in branches
    }
    bounds: dict[str, float] = {}
    unproven = {name: 0 for name in branches.values()}
    certified_seconds = 0
    first_missing: int | None = None
    for step in execution.steps:
        path = step.simulation
        if (
            path is None
            or path.disturbance != "native_second_linear"
            or path.device.step_seconds != 1
            or len(path.interval_certified) != 60
            or not all(path.interval_certified)
            or step.external_continuation != "certified"
        ):
            if first_missing is None:
                first_missing = step.step
            continue
        certified_seconds += 60
        for branch, name in branches.items():
            bound = lower(minimum_net_demand(path, subtrees[branch], devices[branch]))
            bounds[name] = min(bounds.get(name, bound), bound)
            unproven[name] += int(bound < 0)
    if first_missing is None and len(execution.steps) < execution.requested_steps:
        first_missing = len(execution.steps)
    return {
        "certified_seconds": certified_seconds,
        "first_missing_minute": first_missing,
        "minimum_receiving_mw_lower": bounds,
        "receiving_unproven_minutes": unproven,
    }


def relaxed_model(
    model: HighsLinearModel,
    excluded: set[int],
    *,
    objective: Mapping[int, float] | None = None,
) -> HighsLinearModel:
    relaxed = HighsLinearModel()
    for index, (name, low, high) in enumerate(zip(model.names, model.lb, model.ub, strict=True)):
        relaxed.var(name, low, high, objective=objective.get(index, 0) if objective else 0)
    for index, (row, low, high, name) in enumerate(
        zip(model.rows, model.row_lb, model.row_ub, model.row_names, strict=True)
    ):
        if index not in excluded:
            relaxed.constraint(row, low, high, name)
    return relaxed


def parse_incomer_overrides(
    parser: argparse.ArgumentParser,
    requested: list[tuple[str, str]],
    base: float | None,
) -> dict[str, float]:
    overrides: dict[str, float] = {}
    for branch, raw in requested:
        try:
            value = float(raw)
        except ValueError:
            parser.error("an incomer override value must be a number")
        if base is None or branch in overrides or not isfinite(value) or value < 0:
            parser.error(
                "an incomer override requires a base value, a unique branch and nonnegative MW"
            )
        overrides[branch] = value
    return overrides


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--storage-commands", type=Path)
    parser.add_argument("--renewable-targets", type=Path)
    parser.add_argument("--renewable-target-weight", type=float, default=0.08)
    parser.add_argument("--minimum-incomer-import-mw", type=float)
    parser.add_argument(
        "--incomer-margin-override",
        nargs=2,
        action="append",
        default=[],
        metavar=("BRANCH", "MW"),
    )
    parser.add_argument("--incomer-net-demand-drop-mw-per-minute", type=float)
    parser.add_argument(
        "--incomer-net-demand-drop-override",
        nargs=2,
        action="append",
        default=[],
        metavar=("BRANCH", "MW"),
    )
    parser.add_argument("--aggregate-headroom-scale", type=float, default=1.0)
    parser.add_argument("--retry-unscaled-aggregate-headroom", action="store_true")
    parser.add_argument("--candidate-pcc-power-factor", type=float)
    parser.add_argument("--check-finite-load-switch", action="store_true")
    parser.add_argument("--reserve-incomer-load-switch", action="store_true")
    parser.add_argument("--anticipate-incomer-load-switch", action="store_true")
    parser.add_argument(
        "--anticipate-device-braking",
        action="store_true",
        help="form receiving margins from forecast renewable actuator limits",
    )
    parser.add_argument("--verify-incomer-import", action="store_true")
    parser.add_argument(
        "--anticipate-incomer-load-uncertainty",
        action="store_true",
        help="reserve each feeder's local forecast load band before downward movement",
    )
    parser.add_argument("--separate-held-renewable-availability", action="store_true")
    parser.add_argument("--refine-renewable-apparent-power", action="store_true")
    parser.add_argument("--forecast-only", action="store_true")
    args = parser.parse_args()
    minimum = args.minimum_incomer_import_mw
    if minimum is not None and (not isfinite(minimum) or minimum < 0):
        parser.error("incomer margin must be finite and nonnegative")
    if args.verify_incomer_import and minimum is None:
        parser.error("continuous incomer verification requires declared receiving terminals")
    if args.reserve_incomer_load_switch and (minimum is None or not args.check_finite_load_switch):
        parser.error(
            "local load-switch reserve requires split held-load checks and an incomer floor"
        )
    maximum_drop = args.incomer_net_demand_drop_mw_per_minute
    anticipate_braking = bool(args.anticipate_device_braking)
    use_incomer_anticipation = maximum_drop is not None or anticipate_braking
    drop_overrides = parse_incomer_overrides(
        parser, args.incomer_net_demand_drop_override, maximum_drop
    )
    margin_overrides = parse_incomer_overrides(parser, args.incomer_margin_override, minimum)
    if maximum_drop is not None and (
        not isfinite(maximum_drop)
        or maximum_drop < 0
        or minimum is None
        or args.storage_commands is None
    ):
        parser.error(
            "incomer anticipation requires storage commands, an incomer floor and nonnegative MW"
        )
    if args.anticipate_incomer_load_switch and (
        not use_incomer_anticipation or not args.reserve_incomer_load_switch
    ):
        parser.error(
            "earlier load-switch reservation requires the local switch and demand-drop options"
        )
    if anticipate_braking and (
        args.storage_commands is None or maximum_drop is not None or not args.verify_incomer_import
    ):
        parser.error(
            "device braking needs fixed storage and certified receiving, without a fixed drop rate"
        )
    if args.anticipate_incomer_load_uncertainty and not anticipate_braking:
        parser.error("incomer load uncertainty requires device braking anticipation")
    scale: float = args.aggregate_headroom_scale
    if not 0 < scale <= 1:
        parser.error("aggregate headroom scale must be within (0, 1]")
    nominal_pf: float | None = args.candidate_pcc_power_factor
    if nominal_pf is not None and not 0 < nominal_pf <= 1:
        parser.error("candidate power factor must be within (0, 1]")
    renewable_weight: float = (
        args.renewable_target_weight if args.renewable_targets is not None else 0
    )
    if args.renewable_targets is not None and not 0 < renewable_weight <= 1:
        parser.error("renewable target weight must be within (0, 1]")
    code_hash = source_digest()
    experiment_hash = sha256(Path(__file__).read_bytes()).hexdigest()
    case_bytes = (args.matched_case / "case.json").read_bytes()
    case = NetworkResearchCase.model_validate_json(case_bytes)
    submitted = json.loads((args.matched_case / "submission.json").read_bytes())
    study = case.fleet_profile
    if study is None or len(case.network.regions) != 1:
        raise ValueError("matched input must contain one frozen fleet profile")
    if args.separate_held_renewable_availability and case.execution_events:
        raise ValueError(
            "separate renewable availability requires an input without disturbance overrides"
        )
    region = case.network.regions[0]
    opening_digest = (
        sha256((args.matched_case / "context.json").read_bytes()).hexdigest()
        if args.storage_commands is not None or args.renewable_targets is not None
        else None
    )
    profile = FleetProfile(
        study,
        region,
        submitted["expected_revision"],
        None,
        case.execution_events,
        profile_energy_events(study, region.id, case.storage_energy_events),
        case.device_command_events,
    )
    original_solve = HighsLinearModel.solve
    rejected: list[HighsLinearModel] = []
    storage_commands: dict[str, tuple[float, ...]] | None = None
    storage_digest = None
    if args.storage_commands is not None:
        raw = args.storage_commands.read_bytes()
        artifact = json.loads(raw)
        if (
            artifact["matched_case_sha256"] != sha256(case_bytes).hexdigest()
            or artifact["opening_sha256"] != opening_digest
        ):
            raise ValueError("storage replay evidence does not match the frozen input and opening")
        passed = [
            row["certified_active_commands_mw"]
            for row in artifact["results"]
            if row["first_uncertified_minute"] is None
            and row["certified_active_commands_mw"] is not None
        ]
        if len(passed) != 1:
            raise ValueError("storage replay evidence must identify one candidate")
        storage_commands = {key: tuple(values) for key, values in passed[0].items()}
        storage_digest = sha256(raw).hexdigest()

    renewable_schedule: dict[str, tuple[float, ...]] = {}
    renewable_digest = None
    if args.renewable_targets is not None:
        raw = args.renewable_targets.read_bytes()
        (schedule,) = json.loads(raw)
        if (
            schedule["scope"] != "forecast_active_power_candidate"
            or schedule["context_sha256"] != opening_digest
            or schedule["region"] != region.id.upper()
        ):
            raise ValueError(
                "renewable preferences require the matched forecast-only active-power plan"
            )
        for row in schedule["branches"].values():
            for key, values in row["renewable_mw"].items():
                if key in renewable_schedule or any(
                    not isfinite(value) or value < 0 for value in values
                ):
                    raise ValueError(
                        "renewable preferences must identify unique devices and finite MW"
                    )
                renewable_schedule[key] = tuple(values)
        renewable_digest = sha256(raw).hexdigest()

    roots: tuple[tuple[int, float], ...] = ()
    branch_ids: tuple[str, ...] = ()
    if minimum is not None:
        base_floor: float = minimum
        _, ports, identity = prepare_interval_profile(study, region)
        network = ports.domain.network
        branch_ids = identity.branch_ids
        roots = tuple(
            (index, margin_overrides.get(branch_ids[index], base_floor))
            for index, branch in enumerate(network.branches)
            if branch.parent == network.slack
        )
        meters = {(row.flow_branch_id, row.station_bus) for row in study.daily_power_factor_lines}
        if not roots or any(
            (branch_ids[i], network.buses[network.branches[i].child]) not in meters
            for i, _ in roots
        ):
            raise ValueError("incomer constraint requires a registered receiving-end meter")
    if not (drop_overrides.keys() | margin_overrides.keys()) <= {branch_ids[i] for i, _ in roots}:
        parser.error("incomer overrides must name the declared receiving terminals")
    drop_by_branch = {
        i: drop_overrides[branch_ids[i]] for i, _ in roots if branch_ids[i] in drop_overrides
    }

    def construct_backup(
        domain: UnifiedDomain,
        state: MultiDeviceState,
        checkpoints: tuple[StorageEnergyCheckpoint, ...],
        solve: Callable[[LinearDispatchInput], TubeCommand],
    ) -> UnifiedDomain:
        if nominal_pf is not None and domain.network.enforce_power_factor:
            raise ValueError(
                "candidate PF tuning requires a forecast with a separate PF assessment"
            )
        if args.check_finite_load_switch or args.separate_held_renewable_availability:
            research = type(domain.research).model_validate(
                {
                    **domain.research.model_dump(),
                    "check_finite_load_switch": bool(args.check_finite_load_switch),
                    "separate_held_renewable_availability": bool(
                        args.separate_held_renewable_availability
                    ),
                }
            )
            domain = domain.model_copy(update={"research": research})
        target_by_axis = {
            i: renewable_schedule[resource.resource_id]
            for i, resource in enumerate(domain.devices.resources)
            if resource.kind in ("wind", "pv") and resource.resource_id in renewable_schedule
        }
        if renewable_weight and (
            not target_by_axis
            or len(target_by_axis) != len(renewable_schedule)
            or any(len(row) != len(domain.forecasts) for row in target_by_axis.values())
        ):
            raise ValueError("renewable preferences differ from the device or forecast axes")
        switch_floors = (
            load_switch_incomer_floors(domain, roots) if args.reserve_incomer_load_switch else {}
        )
        time_floors = (
            anticipated_incomer_floors(
                domain,
                state,
                storage_commands,
                roots,
                maximum_drop or 0.0,
                drop_by_branch,
                switch_floors if args.anticipate_incomer_load_switch else None,
                device_braking=anticipate_braking,
                include_load_uncertainty=bool(args.anticipate_incomer_load_uncertainty),
            )
            if storage_commands is not None and use_incomer_anticipation
            else ()
        )

        def floors_for_step(step: int) -> tuple[tuple[int, float], ...]:
            floors = time_floors[step] if time_floors else roots
            if step in switch_floors:
                floors = tuple(
                    (branch, max(anticipated, local))
                    for (branch, anticipated), (_, local) in zip(
                        floors, switch_floors[step], strict=True
                    )
                )
            return floors

        def solve_incomers(inputs: LinearDispatchInput) -> TubeCommand:
            step = inputs.forecast_step
            floors = inputs.candidate_receiving_floors or floors_for_step(step)
            pcc_minimum = inputs.network.pcc_min_mw
            crosses_load_switch = (
                domain.research.check_finite_load_switch
                and step + 1 < len(domain.forecasts)
                and domain.forecasts[step].loads != domain.forecasts[step + 1].loads
            )
            floor = (
                inputs.candidate_import_floor_mw
                if crosses_load_switch or args.retry_unscaled_aggregate_headroom
                else pcc_minimum + scale * (inputs.candidate_import_floor_mw - pcc_minimum)
            )
            return solve(
                replace(
                    inputs,
                    candidate_receiving_floors=floors,
                    candidate_import_floor_mw=floor,
                    preferred_renewable_endpoints_mw=tuple(
                        (axis, targets[step]) for axis, targets in target_by_axis.items()
                    ),
                    renewable_endpoint_weight=renewable_weight,
                    refine_renewable_apparent_power=bool(args.refine_renewable_apparent_power),
                    network=(
                        replace(inputs.network, power_factor_minimum=nominal_pf)
                        if nominal_pf is not None
                        else inputs.network
                    ),
                )
            )

        return build_linear_finite_backup(
            domain,
            state,
            checkpoints,
            solve_incomers,
            storage_active_commands_mw=storage_commands,
            preferred_headroom_scale=scale if args.retry_unscaled_aggregate_headroom else 1.0,
            certified_receiving_floors=(
                tuple(map(floors_for_step, range(len(domain.forecasts))))
                if args.verify_incomer_import
                else None
            ),
        )

    metadata = {
        "frozen_revision": submitted["expected_revision"],
        "code_sha256": code_hash,
        "experiment_sha256": experiment_hash,
        "runtime": research_runtime(),
        "storage_candidate_sha256": storage_digest,
        "renewable_target_sha256": renewable_digest,
        "renewable_target_weight": renewable_weight,
        "incomer_minimum_mw": {branch_ids[i]: floor for i, floor in roots},
        "incomer_net_demand_drop_mw_per_minute": maximum_drop,
        "incomer_net_demand_drop_overrides_mw_per_minute": drop_overrides,
        "aggregate_headroom_scale": scale,
        "retry_unscaled_aggregate_headroom": bool(args.retry_unscaled_aggregate_headroom),
        "candidate_pcc_power_factor": nominal_pf,
        "refine_renewable_apparent_power": bool(args.refine_renewable_apparent_power),
        "check_finite_load_switch": bool(args.check_finite_load_switch),
        "reserve_incomer_load_switch": bool(args.reserve_incomer_load_switch),
        "anticipate_incomer_load_switch": bool(args.anticipate_incomer_load_switch),
        "anticipate_device_braking": anticipate_braking,
        "anticipate_incomer_load_uncertainty": bool(args.anticipate_incomer_load_uncertainty),
        "verify_incomer_import": bool(args.verify_incomer_import),
        "separate_held_renewable_availability": bool(args.separate_held_renewable_availability),
        "keep_full_aggregate_headroom_at_load_switch": bool(args.check_finite_load_switch),
    }
    captured_minutes = 0

    def report_finite_proof(domain: UnifiedDomain, initial: DeviceState) -> None:
        nonlocal captured_minutes
        backup = domain.finite_backup
        if backup is not None:
            captured_minutes = len(backup.commands)
            print(f"Certified finite plan with {captured_minutes} minutes", flush=True)
            plan_path = args.output.with_suffix(".plan.json")
            plan_path.parent.mkdir(parents=True, exist_ok=True)
            with plan_path.open("x", encoding="utf-8") as plan_file:
                json.dump(
                    {
                        **metadata,
                        "domain": domain.model_dump(mode="json"),
                        "initial": initial.model_dump(mode="json"),
                    },
                    plan_file,
                    ensure_ascii=False,
                    indent=2,
                    allow_nan=False,
                )
            if args.forecast_only:
                raise ForecastCaptured

    def observe_solve(
        model: HighsLinearModel,
        time_limit_seconds: float = 180.0,
        mip_gap: float = 1e-4,
        *,
        trace: ExecutionObserver | None = None,
    ):
        outcome = original_solve(model, time_limit_seconds, mip_gap, trace=trace)
        if not outcome.success:
            rejected.append(model)
            del rejected[:-3]
        return outcome

    def unavailable(*args: object, **kwargs: object) -> NoReturn:
        raise UncertifiedIntervalPlan(
            "reference failure injected for isolated proof", ac_assessed=False
        )

    def report_execution_progress(update: ProgressUpdate) -> None:
        rolling = update.rolling
        if rolling is not None and rolling.phase == "completed":
            print(
                f"Closed-loop replay reached {rolling.end_minute}/{rolling.total_minutes} minutes",
                flush=True,
            )

    start = monotonic()
    request = ResearchSimulationRequest.model_validate(submitted["request"])
    try:
        with (
            patch.object(
                single_interval.IntervalNumericalPorts,
                "propose_with_network",
                unavailable,
            ),
            patch.object(HighsLinearModel, "solve", observe_solve),
            patch.object(single_fleet_execution, "build_linear_finite_backup", construct_backup),
            patch.object(
                single_fleet_execution,
                "run_unified_feedback",
                observe_feedback(single_fleet_execution.run_unified_feedback, report_finite_proof),
            ),
        ):
            result = run_simulation(
                request,
                progress_callback=None if args.forecast_only else report_execution_progress,
                input_case=profile,
            )
    except ForecastCaptured:
        write_summary(
            args.output,
            {
                **metadata,
                "elapsed_seconds": monotonic() - start,
                "forecast_certified_minutes": captured_minutes,
                "completed_minutes": 0,
            },
        )
        return
    execution = result.single_execution
    if execution is None or execution.unified is None:
        raise ValueError("the matched submission did not reach single-grid execution")
    diagnoses: list[dict[str, object]] = []
    for model in rejected:
        feasible_without: list[tuple[str, ...]] = []
        groups = sorted(set(model.row_names))
        for excluded in (*combinations(groups, 1), *combinations(groups, 2)):
            if any(set(required) <= set(excluded) for required in feasible_without):
                continue
            indices = {i for i, name in enumerate(model.row_names) if name in excluded}
            relaxed = relaxed_model(model, indices)
            if relaxed.solve(time_limit_seconds=2).success:
                feasible_without.append(excluded)
        incomer_rows = tuple(
            i for i, name in enumerate(model.row_names) if name == "branch_receiving_import"
        )
        shortfall: dict[str, float | None] = {}
        for row, (branch, _) in zip(incomer_rows, roots, strict=True):
            objective = {i: -value for i, value in model.rows[row].items()}
            outcome = relaxed_model(model, {row}, objective=objective).solve(time_limit_seconds=2)
            shortfall[branch_ids[branch]] = (
                model.row_lb[row] + outcome.fun if outcome.success else None
            )
        diagnoses.append(
            {
                "rows": len(model.rows),
                "minimal_constraint_group_removals": feasible_without,
                "shortfall_mw_when_only_that_floor_is_removed": shortfall,
            }
        )

    backup = execution.unified.domain.finite_backup
    last_state = execution.unified.steps[-1].after if execution.unified.steps else None
    record = {
        **metadata,
        "elapsed_seconds": monotonic() - start,
        "code_sha256": execution.input_record.code_sha256 if execution.input_record else code_hash,
        "source": backup.source if backup else None,
        "forecast_certified_minutes": captured_minutes,
        "completed_minutes": execution.completed_minutes,
        "reason": execution.reason,
        "anticipates_load_drops": backup.anticipates_load_drops if backup else None,
        "lp_diagnostics_for_last_rejections": diagnoses,
        "bill": result.execution_bill.model_dump(mode="json") if result.execution_bill else None,
        "network": result.execution_network.model_dump(mode="json")
        if result.execution_network
        else None,
        "lines": result.daily_power_factor.model_dump(mode="json")
        if result.daily_power_factor
        else None,
        "terminal_state": last_state.model_dump(mode="json") if last_state else None,
        "native_incomers": native_incomer_evidence(
            execution.unified, {branch: branch_ids[branch] for branch, _ in roots}
        ),
    }
    write_summary(args.output, record)


def write_summary(path: Path, record: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as output:
        json.dump(record, output, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(record, ensure_ascii=True, indent=2), flush=True)


if __name__ == "__main__":
    main()
