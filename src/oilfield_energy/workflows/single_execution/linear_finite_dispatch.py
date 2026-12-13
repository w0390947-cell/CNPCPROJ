"""Build a finite purchase schedule and certify it on the original plant."""

from collections.abc import Callable, Mapping
from dataclasses import replace
from math import fsum, isfinite

from oilfield_energy.modules.control.api import held_energy_return_commands
from oilfield_energy.modules.dispatch.contracts import (
    CommandNetworkResponse,
    LinearDispatchInput,
    StorageEnergyCheckpoint,
)
from oilfield_energy.modules.power_flow.api import linearize_ac_dispatch
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import (
    midpoint_state,
    point_box,
    propagate_device_command,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    DeviceState,
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)

from .allocation import renewable_braking_models
from .contracts_renewable_forecast import RENEWABLE_FEEDER_RECEIVING_RESERVE_MW
from .contracts_unified import (
    FiniteBackup,
    FiniteBackupPurchaseComparison,
    SingleForecastEnvelope,
    UnifiedDomain,
)
from .feeder_receiving_reserve import anticipated_incomer_floors, load_switch_incomer_floors
from .finite_backup import certified_finite_purchase, certify_finite_minute, certify_finite_plan
from .finite_voltage_guard import nominal_voltage_margin_pu, prepare_load_voltage_solver
from .load_dynamics import finite_path_forecast
from .network import device_model_at, finite_receiving_power_lower, nominal_bus_demands

ReceivingFloors = tuple[tuple[int, float], ...]
_RECEIVING_RETRY_MARGIN_MW = 0.001
# Larger nominal margin is reserved for constructing a missing safe fallback.
_BACKUP_RECEIVING_MARGIN_MW = 0.008
# A small interior margin in the candidate LP for a voltage linearization at a load switch.
_FOLLOWING_VOLTAGE_MARGIN_PU = 0.00005


def prefer_economic_finite_backup(
    domain: UnifiedDomain,
    initial: MultiDeviceState,
    solve: Callable[[LinearDispatchInput], TubeCommand],
    *,
    receiving_branches: tuple[int, ...] = (),
    checkpoints_without_reference: tuple[StorageEnergyCheckpoint, ...] = (),
) -> UnifiedDomain:
    """Compare purchase bounds among plans that satisfy the declared safety scope."""
    incumbent = domain.finite_backup
    if incumbent is not None:
        receiving_branches = (*receiving_branches, *(
            branch for branch in incumbent.required_receiving_branches if branch not in receiving_branches
        ))
    if not receiving_branches and (incumbent is None or incumbent.source != "dispatch_reference"):
        return domain
    if receiving_branches:
        if len(set(receiving_branches)) != len(receiving_branches) or any(
            not 0 <= i < len(domain.network.branches) for i in receiving_branches
        ):
            raise ValueError("required receiving lines must match the finite network")
        research = domain.research
        if (
            research.forecast_interpolation == "hold"
            and research.track_outgoing_load_envelope
            and research.within_step_disturbance == "bounded_load_change"
        ):
            domain = domain.model_copy(update={
                "research": research.model_copy(update={
                    "check_finite_load_switch": True,
                    "separate_held_renewable_availability": True,
                }),
            })
        if incumbent is not None:
            incumbent = incumbent.model_copy(update={"required_receiving_branches": receiving_branches})
            domain = domain.model_copy(update={"finite_backup": incumbent})

    initial_box = point_box(initial)
    reference = None
    if incumbent is not None:
        try:
            reference = certified_finite_purchase(domain, initial_box)
        except ValueError:
            pass
    if reference is not None and reference.low <= 0:
        return domain

    margins = (RENEWABLE_FEEDER_RECEIVING_RESERVE_MW,)
    if receiving_branches and reference is None:
        margins = (*margins, _BACKUP_RECEIVING_MARGIN_MW)
    trials = [(margin, False, solve) for margin in margins]
    # A startup can have valid physical voltage without room for the solver's extra margin.
    if reference is None and _allows_voltage_limit_trial(domain, receiving_branches):
        trials.extend((margin, True, solve) for margin in margins)
        following_solver = _prepare_following_voltage_solver(domain, solve)
        if following_solver is not None:
            trials.extend((margin, True, following_solver) for margin in margins)
        prepared_solver = prepare_load_voltage_solver(domain, solve)
        if prepared_solver is not None:
            trials.extend((margin, True, prepared_solver) for margin in margins)
    failures: list[str] = []
    for margin, try_voltage_limit, trial_solver in trials:
        try:
            candidate = _scoped_linear_candidate(
                domain, initial, trial_solver,
                incumbent.checkpoints if incumbent is not None else checkpoints_without_reference,
                receiving_branches, margin,
                try_voltage_limit=try_voltage_limit,
            )
            if reference is None:
                return candidate if try_voltage_limit else _prefer_voltage_candidate(candidate, initial, solve)
            purchase = certified_finite_purchase(candidate, initial_box)
        except ValueError as error:
            trial = f"{margin:g} MW" if receiving_branches else ""
            if try_voltage_limit:
                trial += " at physical voltage limits"
            if trial_solver is not solve:
                trial += " with load transition preparation"
            failures.append(f"{trial}: {error}" if trial else str(error))
        else:
            break
    else:
        if receiving_branches and reference is None:
            if domain.research.forecast_interpolation == "hold" and isinstance(
                domain.devices, MultiDeviceModel
            ):
                for margin in margins:
                    floors = tuple((index, margin) for index in receiving_branches)
                    if not load_switch_incomer_floors(domain, floors):
                        break
                    try:
                        return _scoped_linear_candidate(
                            domain, initial, solve,
                            incumbent.checkpoints if incumbent is not None else checkpoints_without_reference,
                            receiving_branches, margin, anticipate_local_drop=True,
                        )
                    except ValueError as error:
                        failures.append(f"{margin:g} MW with local load drop: {error}")
            raise ValueError("; ".join(failures))
        return _prefer_voltage_candidate(domain, initial, solve, reference)
    assert reference is not None
    if purchase.high >= reference.low:
        return _prefer_voltage_candidate(domain, initial, solve, reference)
    chosen = _record_purchase_improvement(candidate, reference, purchase)
    return _prefer_voltage_candidate(chosen, initial, solve, purchase)


def _allows_voltage_limit_trial(domain: UnifiedDomain, receiving_branches: tuple[int, ...]) -> bool:
    devices = domain.devices
    return (
        bool(receiving_branches)
        and isinstance(devices, MultiDeviceModel)
        and not devices.storages
        and any(resource.kind in ("wind", "pv") for resource in devices.resources)
    )


def _prepare_following_voltage_solver(
    domain: UnifiedDomain, solve: Callable[[LinearDispatchInput], TubeCommand],
) -> Callable[[LinearDispatchInput], TubeCommand] | None:
    research = domain.research
    if research.forecast_interpolation != "hold" or (
        research.within_step_disturbance != "zero_order_hold" and not research.check_finite_load_switch
    ):
        return None
    switches = {
        k: following
        for k, (current, following) in enumerate(zip(domain.forecasts[:-1], domain.forecasts[1:], strict=True))
        if current.loads != following.loads
    }
    if not switches:
        return None

    def solve_with_following_voltage(inputs: LinearDispatchInput) -> TubeCommand:
        forecast = switches.get(inputs.forecast_step)
        following = (
            _linear_response(domain, inputs.model, inputs.state, inputs.storage_command, forecast)
            if forecast is not None else None
        )
        return solve(replace(
            inputs,
            candidate_voltage_margin_pu=max(inputs.candidate_voltage_margin_pu, _FOLLOWING_VOLTAGE_MARGIN_PU),
            following_voltage_response=following,
        ))

    return solve_with_following_voltage


def _scoped_linear_candidate(
    domain: UnifiedDomain,
    initial: MultiDeviceState,
    solve: Callable[[LinearDispatchInput], TubeCommand],
    checkpoints: tuple[StorageEnergyCheckpoint, ...],
    receiving_branches: tuple[int, ...],
    receiving_margin_mw: float,
    *,
    try_voltage_limit: bool = False,
    anticipate_local_drop: bool = False,
) -> UnifiedDomain:
    floors = tuple((index, receiving_margin_mw) for index in receiving_branches)
    schedule = (floors,) * len(domain.forecasts) if floors else None
    if anticipate_local_drop:
        devices = domain.devices
        if not isinstance(devices, MultiDeviceModel):
            raise ValueError("local load-drop planning requires an identified fleet")
        # The same checkpoint-constrained commands are used by the final proof.
        # A rise on another feeder cannot offset this feeder's falling load.
        templates = _storage_templates(domain, devices, initial, checkpoints, None)
        storage = {
            r.resource_id: tuple(cmd.p_mw[i] for cmd in templates)
            for i, r in enumerate(devices.resources) if r.kind == "storage"
        }
        schedule = anticipated_incomer_floors(
            domain, initial, storage, floors, 0.0,
            load_switch_floors=load_switch_incomer_floors(domain, floors),
            device_braking=True, include_load_uncertainty=True,
        )
    candidate = build_linear_finite_backup(
        domain, initial, checkpoints, solve,
        certified_receiving_floors=schedule,
        try_voltage_limit=try_voltage_limit,
    )
    if not receiving_branches:
        return candidate
    backup = candidate.finite_backup
    assert backup is not None
    return candidate.model_copy(update={
        "finite_backup": backup.model_copy(update={
            "required_receiving_branches": receiving_branches,
            "receiving_planning_margin_mw": receiving_margin_mw,
        }),
    })


def _prefer_voltage_candidate(
    domain: UnifiedDomain,
    initial: MultiDeviceState,
    solve: Callable[[LinearDispatchInput], TubeCommand],
    reference: PowerInterval | None = None,
) -> UnifiedDomain:
    """Try the physical voltage limits in the linear solver for a renewable-only site."""
    backup = domain.finite_backup
    if backup is None or not _allows_voltage_limit_trial(domain, backup.required_receiving_branches):
        return domain

    initial_box = point_box(initial)
    try:
        reference = reference if reference is not None else certified_finite_purchase(domain, initial_box)
        if reference.low <= 0:
            return domain
        candidate = _scoped_linear_candidate(
            domain, initial, solve, backup.checkpoints, backup.required_receiving_branches,
            backup.receiving_planning_margin_mw or RENEWABLE_FEEDER_RECEIVING_RESERVE_MW,
            try_voltage_limit=True,
        )
        purchase = certified_finite_purchase(candidate, initial_box)
    except ValueError:
        return domain
    if purchase.high >= reference.low:
        return domain
    return _record_purchase_improvement(candidate, reference, purchase)


def _record_purchase_improvement(
    candidate: UnifiedDomain, reference: PowerInterval, purchase: PowerInterval,
) -> UnifiedDomain:
    comparison = FiniteBackupPurchaseComparison(reference_mwh=reference, selected_mwh=purchase)
    backup = candidate.finite_backup
    assert backup is not None
    return candidate.model_copy(
        update={
            "finite_backup": backup.model_copy(
                update={
                    "purchase_comparison": comparison,
                }
            )
        }
    )


def build_linear_finite_backup(
    domain: UnifiedDomain,
    initial: MultiDeviceState,
    checkpoints: tuple[StorageEnergyCheckpoint, ...],
    solve: Callable[[LinearDispatchInput], TubeCommand],
    *,
    storage_active_commands_mw: Mapping[str, tuple[float, ...]] | None = None,
    preferred_headroom_scale: float = 1.0,
    certified_receiving_floors: tuple[ReceivingFloors, ...] | None = None,
    try_voltage_limit: bool = False,
) -> UnifiedDomain:
    """Certify a finite candidate, with optional headroom and branch direction checks.

    A branch entry supplies the index and nominal lower import limit for the
    solver. The continuous exchange certificate itself requires nonnegative power.
    """
    if not 0 < preferred_headroom_scale <= 1:
        raise ValueError("preferred planning headroom scale must be within (0, 1]")
    devices = domain.devices
    if not isinstance(devices, MultiDeviceModel):
        raise ValueError("linear finite backup requires identified fleet devices")
    end = len(domain.forecasts)
    if certified_receiving_floors is not None and (
        len(certified_receiving_floors) != end
        or any(
            len({branch for branch, _ in row}) != len(row)
            or any(
                not 0 <= branch < len(domain.network.branches) or not isfinite(floor) or floor < 0
                for branch, floor in row
            )
            for row in certified_receiving_floors
        )
    ):
        raise ValueError(
            "receiving floors require a complete schedule with unique, valid branch indices"
        )
    templates = _storage_templates(
        domain, devices, initial, checkpoints, storage_active_commands_mw
    )
    backup = FiniteBackup(commands=templates, checkpoints=checkpoints, source="linear_ac_dispatch")
    braking_models = renewable_braking_models(domain)
    # Only change the backward candidate caps on axes whose opening would
    # already require the reserved movement. All proofs use the installed model.
    fast_decrease = frozenset(
        i for i, r in enumerate(braking_models[0].resources)
        if r.kind in ("wind", "pv")
        and initial.p_mw[i] - r.p.high > 0.96 * r.ramp_p_mw
    )
    if fast_decrease:
        braking_models = renewable_braking_models(domain, fast_decrease=fast_decrease)
    try:
        return _certify_commands(
            domain,
            initial,
            backup,
            solve,
            braking_models,
            (0.0,) * end,
            preferred_headroom_scale,
            certified_receiving_floors,
            try_voltage_limit,
        )
    except ValueError as original:
        forecasts = tuple(finite_path_forecast(domain, k) for k in range(end + 1))
        incoming_reserves = tuple(
            max(
                0.0,
                fsum(
                    old.p_mw.low - new.p_mw.low
                    for old, new in zip(
                        before.loads,
                        after.loads,
                        strict=True,
                    )
                ),
            )
            for before, after in zip(forecasts[:-1], forecasts[1:], strict=True)
        )
        if not any(incoming_reserves):
            raise
        alternative = backup.model_copy(update={"anticipates_load_drops": True})
        try:
            return _certify_commands(
                domain,
                initial,
                alternative,
                solve,
                braking_models,
                incoming_reserves,
                preferred_headroom_scale,
                certified_receiving_floors,
                try_voltage_limit,
            )
        except ValueError as reserved:
            raise ValueError(f"{original} | with load-drop reserve: {reserved}") from reserved


def _storage_templates(
    domain: UnifiedDomain,
    devices: MultiDeviceModel,
    initial: MultiDeviceState,
    checkpoints: tuple[StorageEnergyCheckpoint, ...],
    scheduled: Mapping[str, tuple[float, ...]] | None,
) -> tuple[TubeCommand, ...]:
    end = len(domain.forecasts)
    hold = TubeCommand(p_mw=initial.p_mw, q_mvar=initial.q_mvar)
    if scheduled is not None:
        if set(scheduled) != {storage.resource_id for storage in devices.storages} or any(
            len(values) != end or not all(map(isfinite, values)) for values in scheduled.values()
        ):
            raise ValueError(
                "storage command schedule must cover all installed storage and minutes"
            )
        active = tuple(
            scheduled[resource.resource_id] if resource.kind == "storage" else (power,) * end
            for resource, power in zip(devices.resources, hold.p_mw, strict=True)
        )
        return tuple(
            TubeCommand(p_mw=power, q_mvar=hold.q_mvar) for power in zip(*active, strict=True)
        )

    targets = {
        task.resource_id: task.energy_mwh
        for task in domain.energy_tasks
        if task.resource_id is not None and task.deadline_step == end
    }
    for checkpoint in checkpoints:
        if checkpoint.minute == end:
            band = targets.get(checkpoint.storage_id)
            targets[checkpoint.storage_id] = PowerInterval(
                low=max(checkpoint.low_mwh, band.low) if band else checkpoint.low_mwh,
                high=min(checkpoint.high_mwh, band.high) if band else checkpoint.high_mwh,
            )
    return held_energy_return_commands(devices, initial, (hold,) * end, targets)


def _certify_commands(
    domain: UnifiedDomain,
    initial: MultiDeviceState,
    backup: FiniteBackup,
    solve: Callable[[LinearDispatchInput], TubeCommand],
    braking_models: tuple[DeviceModel, ...],
    incoming_reserves_mw: tuple[float, ...],
    preferred_headroom_scale: float,
    certified_receiving_floors: tuple[ReceivingFloors, ...] | None,
    try_voltage_limit: bool,
) -> UnifiedDomain:
    box = point_box(initial)
    storage = tuple(resource.kind == "storage" for resource in domain.devices.resources)
    commands: list[TubeCommand] = []
    for k, (template, following, reserve) in enumerate(
        zip(backup.commands, braking_models, incoming_reserves_mw, strict=True)
    ):
        model = device_model_at(domain, k)
        forecast = finite_path_forecast(domain, k)
        state = midpoint_state(box)
        curve = _linear_response(domain, model, state, template, forecast)
        width = fsum(load.p_mw.high - load.p_mw.low for load in forecast.loads)
        pcc = domain.network
        usable_range = pcc.pcc_max_mw - pcc.pcc_min_mw
        headroom = min(max(0.14, 2.8 * width), usable_range / 3)
        failures: list[str] = []
        voltage_margin_pu = nominal_voltage_margin_pu(pcc)
        trials = ((headroom, 1), (headroom + 0.08, 2), (headroom + 0.20, 4))
        switches_load = (
            domain.research.check_finite_load_switch
            and k + 1 < len(domain.forecasts)
            and forecast.loads != domain.forecasts[k + 1].loads
        )
        if preferred_headroom_scale < 1 and not switches_load:
            economical = headroom * preferred_headroom_scale
            trials = ((economical, 1), ((economical + headroom) / 2, 1), *trials)
        if try_voltage_limit:
            trials = ((trials[0][0], 0), *trials)
        for trial_headroom, voltage_scale in trials:
            try:
                command, successor = _certify_dispatch_trial(
                    domain,
                    backup,
                    box,
                    storage,
                    solve,
                    LinearDispatchInput(
                        model,
                        following,
                        state,
                        template,
                        curve,
                        pcc.pcc_min_mw + min(trial_headroom, 2 * usable_range / 3) + reserve,
                        voltage_margin_pu * voltage_scale,
                        candidate_receiving_floors=(
                            ()
                            if certified_receiving_floors is None
                            else certified_receiving_floors[k]
                        ),
                        forecast_step=k,
                    ),
                )
            except ValueError as exc:
                failures.append(str(exc))
                continue
            commands.append(command)
            box = successor
            break
        else:
            raise ValueError(f"linear finite backup minute {k + 1}: " + " | ".join(failures))

    prepared = domain.model_copy(
        update={
            "finite_backup": backup.model_copy(update={"commands": tuple(commands)}),
        }
    )
    certify_finite_plan(prepared, point_box(initial), 0, ())
    return prepared


def _certify_dispatch_trial(
    domain: UnifiedDomain,
    backup: FiniteBackup,
    box: DeviceBox,
    storage: tuple[bool, ...],
    solve: Callable[[LinearDispatchInput], TubeCommand],
    inputs: LinearDispatchInput,
) -> tuple[TubeCommand, DeviceBox]:
    unproven: tuple[tuple[int, float], ...] = ()
    for _ in range(4):
        proposal = solve(inputs)
        if any(
            fixed and power != scheduled
            for fixed, power, scheduled in zip(
                storage, proposal.p_mw, inputs.storage_command.p_mw, strict=True
            )
        ):
            raise ValueError("linear dispatch changed a fixed active storage command")
        command, successor, proof = certify_finite_minute(
            domain, backup, box, inputs.forecast_step, proposal, storage, False
        )
        # Movement at the next step must fit the backward renewable envelope.
        validate_device_box(inputs.following, successor)
        if not inputs.candidate_receiving_floors:
            return command, successor
        bounds = finite_receiving_power_lower(domain, inputs.forecast_step, box, successor, proof)
        unproven = tuple(
            (branch, bounds[branch])
            for branch, _ in inputs.candidate_receiving_floors
            if bounds[branch] < 0
        )
        revised = tuple(
            (
                branch,
                floor - bounds[branch] + _RECEIVING_RETRY_MARGIN_MW
                if bounds[branch] < 0
                else floor,
            )
            for branch, floor in inputs.candidate_receiving_floors
        )
        if revised == inputs.candidate_receiving_floors:
            return command, successor
        inputs = replace(inputs, candidate_receiving_floors=revised)
    detail = ", ".join(f"branch {branch}: {bound:.9g} MW" for branch, bound in unproven)
    raise ValueError(
        f"continuous receiving power unproven after local floor refinements ({detail})"
    )


def _linear_response(
    domain: UnifiedDomain,
    model: DeviceModel,
    state: DeviceState,
    anchor: TubeCommand,
    forecast: SingleForecastEnvelope,
) -> CommandNetworkResponse:
    endpoint = propagate_device_command(model, state, anchor)
    network = domain.network
    locations = tuple(dict.fromkeys(resource.bus for resource in model.resources))
    p, q = nominal_bus_demands(domain, endpoint, forecast)
    flow = linearize_ac_dispatch(network, p, q, locations, increment_mva=0.001)
    bus_positions = {bus: i for i, bus in enumerate(locations)}
    active_columns = tuple(
        tuple(-resource.alpha_p * x for x in flow.active_columns[bus_positions[resource.bus]])
        for resource in model.resources
    )
    reactive_columns = tuple(
        tuple(-model.alpha_q * x for x in flow.reactive_columns[bus_positions[resource.bus]])
        for resource in model.resources
    )
    rows = tuple(zip(*active_columns, *reactive_columns, strict=True))
    x = (*anchor.p_mw, *anchor.q_mvar)
    intercept = tuple(
        value - fsum(a * b for a, b in zip(row, x, strict=True))
        for value, row in zip(flow.center, rows, strict=True)
    )
    return CommandNetworkResponse(
        intercept,
        rows,
        network.slack,
        len(network.buses),
        tuple(branch.rating_mva for branch in network.branches),
        network.voltage_min_pu,
        network.voltage_max_pu,
        network.pcc_min_mw,
        network.pcc_max_mw,
        network.pf_min,
        enforce_power_factor=network.enforce_power_factor,
    )
