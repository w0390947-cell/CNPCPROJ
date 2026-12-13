"""HiGHS adapter for minute active-power plans on radial feeders."""

from collections.abc import Mapping
from math import fsum, isclose, isfinite

from oilfield_energy.modules.resources.api import (
    active_settling_resolution,
    certify_device_transition,
    point_box,
    propagate_device_command,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)

from ..contracts_feeder_active import (
    FeederActiveHorizon,
    FeederActivePlan,
    FeederActiveSettings,
    ObservedActiveInputs,
    SlotStorageSchedule,
)
from .highs_model import HighsLinearModel

_SUPPORTED_ACTIVE_KINDS = ("pv", "storage", "wind")
FEEDER_CAPACITY_BOUND_ROUNDOFF_MW = 1e-10
FEEDER_CLIPPING_MODE_COMPARISON_MW = 1e-7
FEEDER_ACTIVE_MIP_RELATIVE_GAP = 1e-6


def _fixed_storage_endpoint_power(
    devices: MultiDeviceModel,
    initial: MultiDeviceState,
    commands: tuple[TubeCommand, ...],
    terminal_mwh: Mapping[str, float],
) -> dict[int, tuple[float, ...]]:
    """Replay the storage projection with the original signed energy law."""
    axes = tuple(
        i for i, resource in enumerate(devices.resources) if resource.kind == "storage"
    )
    storage = devices.model_copy(
        update={"resources": tuple(devices.resources[i] for i in axes)}
    )
    state = MultiDeviceState(
        p_mw=tuple(initial.p_mw[i] for i in axes),
        q_mvar=tuple(initial.q_mvar[i] for i in axes),
        storage_energy_mwh=initial.storage_energy_mwh,
    )
    powers = [state.p_mw]
    for minute, command in enumerate(commands):
        if len(command.p_mw) != len(devices.resources) or len(command.q_mvar) != len(
            devices.resources
        ):
            raise ValueError(
                "fixed storage requires the same resource axes as the reference plan"
            )
        local = TubeCommand(
            p_mw=tuple(command.p_mw[i] for i in axes),
            q_mvar=tuple(command.q_mvar[i] for i in axes),
        )
        try:
            certify_device_transition(storage, point_box(state), local)
        except ValueError as error:
            raise ValueError(
                f"fixed storage transition rejected at minute {minute}: {error}"
            ) from error
        state = propagate_device_command(storage, state, local)
        powers.append(state.p_mw)
    if any(
        not isclose(value, terminal_mwh[key], rel_tol=0, abs_tol=1e-8)
        for key, value in state.storage_energy_mwh.items()
    ):
        raise ValueError("fixed storage does not attain the matched terminal energy")
    return dict(zip(axes, zip(*powers, strict=True), strict=True))


def solve_feeder_active_plan(
    horizon: FeederActiveHorizon,
    initial: MultiDeviceState,
    terminal_mwh: Mapping[str, float],
    settings: FeederActiveSettings,
    *,
    observed: ObservedActiveInputs | None = None,
    fixed_storage_commands: tuple[TubeCommand, ...] | None = None,
    terminal_active_mw: Mapping[str, float] | None = None,
    feeder_purchase_limits_mwh: Mapping[int, float] | None = None,
) -> dict[int, FeederActivePlan]:
    """Construct active-power candidates without AC, reactive power or exact switch energy.

    The solver couples endpoint power through the forecast-limited first-order
    response in each minute. Storage uses trapezoidal charge and discharge
    energy; the exact actuator path and inventory are checked in replay.
    The optional capability-drop diagnostic relaxes clipping at a declining
    availability boundary. It may grant a larger drop than the actual plant.
    When the held period is specified, require the nominal path to remain
    within availability through each minute except at a held-period switch.
    The aggregate-ramp diagnostic retains each feeder's sum of rated command
    movements for each technology and varies the allocation among its assets.
    With fixed storage commands, the signed P trajectory comes from certified
    device transitions and inherits the reference opening and terminal energy.
    A scoped window may also constrain device power at its actual closing state.
    The bill objective uses the frozen prices and a left-grid endpoint estimate
    of absolute storage throughput. An optional per-feeder limit applies to the
    same left-grid purchase integral as the objective. Reactive constraints and
    losses are omitted.
    """
    devices = horizon.devices
    sample_seconds = settings.sample_seconds
    storage_margin_mwh = settings.storage_margin_mwh
    receiving_margin_mw = settings.receiving_margin_mw
    solver_seconds = settings.solver_seconds
    clipping_policy = settings.clipping
    held_switch_period = settings.held_switch_period_minutes
    allow_capability_drop_at_switch = clipping_policy != "hold_within_availability"
    exact_capability_clipping = clipping_policy in ("exact_switch_clip", "fixed_switch_clip")
    fix_clipping_modes = clipping_policy == "fixed_switch_clip"
    minimize_bill = settings.objective == "bill"
    if (
        devices.step_minutes != 1
        or not horizon.loads
        or len(horizon.minute_models) != len(horizon.loads) + 1
        or sample_seconds <= 0
        or 60 % sample_seconds
        or not all(
            isfinite(value) and value >= 0
            for value in (storage_margin_mwh, receiving_margin_mw)
        )
        or not 0 < solver_seconds < float("inf")
        or (
            held_switch_period is not None
            and (
                held_switch_period < 1
                or not exact_capability_clipping
                or observed is None
                or not observed.renewable_left_limits
            )
        )
        or (
            fixed_storage_commands is not None
            and len(fixed_storage_commands) != len(horizon.loads)
        )
    ):
        raise ValueError(
            "joint planning requires a minute model with held forecasts and finite margins"
        )
    if set(terminal_mwh) != {row.resource_id for row in devices.storages}:
        raise ValueError("terminal energy must cover exactly the installed storage")
    terminal_power: Mapping[str, float] = (
        {} if terminal_active_mw is None else terminal_active_mw
    )
    supported = {
        device.resource_id
        for device in devices.resources
        if device.kind in _SUPPORTED_ACTIVE_KINDS
    }
    if any(
        key not in supported or not isfinite(value)
        for key, value in terminal_power.items()
    ):
        raise ValueError(
            "terminal active power must identify a supported device and finite MW"
        )
    fixed_storage = (
        _fixed_storage_endpoint_power(
            devices, initial, fixed_storage_commands, terminal_mwh
        )
        if fixed_storage_commands is not None
        else {}
    )
    if any(
        devices.resources[axis].resource_id in terminal_power
        and not isclose(
            powers[-1],
            terminal_power[devices.resources[axis].resource_id],
            rel_tol=0,
            abs_tol=1e-8,
        )
        for axis, powers in fixed_storage.items()
    ):
        raise ValueError(
            "fixed storage cannot reach the required terminal active power"
        )
    intervals = horizon.minute_models
    if observed is not None and (
        len(observed.availability_mw) != len(intervals)
        or any(
            len(row) != len(devices.resources)
            or any(not isfinite(p) or p < 0 for p in row)
            for row in observed.availability_mw
        )
        or any(len(row) != len(horizon.loads) for row in observed.load_mw.values())
    ):
        raise ValueError(
            "observed availability must cover the forecast and resource axes"
        )
    topology = horizon.topology
    slack = topology.buses[topology.slack]
    if any(
        (resource.bus == slack and (resource.p.low != 0 or resource.p.high != 0))
        or (
            resource.kind not in _SUPPORTED_ACTIVE_KINDS
            and resource.p.low != resource.p.high
        )
        for resource in devices.resources
    ) or any(
        row.bus == slack and (row.lower_mw != 0 or row.upper_mw != 0)
        for loads in horizon.loads
        for row in loads
    ):
        raise ValueError("joint feeder planning requires no slack injection or demand")
    roots = dict(topology.receiving_feeders)
    purchase_limits: Mapping[int, float] = (
        {} if feeder_purchase_limits_mwh is None else feeder_purchase_limits_mwh
    )
    if not purchase_limits.keys() <= roots.keys() or any(
        not isfinite(value) or value < 0 for value in purchase_limits.values()
    ):
        raise ValueError("purchase limits require existing feeder indices and finite nonnegative MWh")
    sampled = (
        observed if observed is not None and observed.renewable_left_limits else None
    )
    if sampled is not None and (
        not allow_capability_drop_at_switch
        or len(sampled.renewable_left_limits) != len(horizon.loads)
        or any(
            len(row) != len(devices.resources) for row in sampled.renewable_left_limits
        )
        or set(sampled.load_mw) != set(roots)
        or set(sampled.feeder_left_limits) != set(roots)
        or set(sampled.closing_load_mw) != set(roots)
        or any(
            len(row) != len(horizon.loads)
            for row in sampled.feeder_left_limits.values()
        )
        or any(
            len(row) != len(horizon.loads) for row in sampled.closing_load_mw.values()
        )
    ):
        raise ValueError(
            "native-grid planning requires aligned feeder limits and switch clipping"
        )
    terminal_storage = {store.resource_id: store for store in devices.storages}
    minute_hours = 1 / 60
    left_weight = (60 + sample_seconds) / 120
    right_weight = 1 - left_weight
    prices = horizon.prices_cny_per_mwh
    rate = horizon.storage_throughput_cny_per_mwh
    if minimize_bill and (rate is None or len(prices) != len(horizon.loads)):
        raise ValueError(
            "the bill objective requires the original forecast-minute prices and rates"
        )
    throughput_rate = rate if minimize_bill and rate is not None else 0.0
    results: dict[int, FeederActivePlan] = {}

    for branch, subtree in roots.items():
        buses = {topology.buses[b] for b in subtree}
        axes = tuple(
            j
            for j, resource in enumerate(devices.resources)
            if resource.bus in buses
            and resource.kind in _SUPPORTED_ACTIVE_KINDS
            and j not in fixed_storage
        )
        feeder_storage = tuple(
            power
            for j, power in fixed_storage.items()
            if devices.resources[j].bus in buses
        )
        fixed_power = (
            tuple(map(fsum, zip(*feeder_storage, strict=True)))
            if feeder_storage
            else (0.0,) * len(intervals)
        )
        fixed_injection = fsum(
            resource.p.low
            for resource in devices.resources
            if resource.bus in buses and resource.kind not in _SUPPORTED_ACTIVE_KINDS
        )
        if observed is not None and branch in observed.load_mw:
            loads = tuple(
                (low - fixed_injection, average - fixed_injection)
                for low, average in observed.load_mw[branch]
            )
        else:
            loads = tuple(
                (
                    fsum(row.lower_mw for row in forecast_loads if row.bus in buses)
                    - fixed_injection,
                    fsum(
                        (row.lower_mw + row.upper_mw) / 2
                        for row in forecast_loads
                        if row.bus in buses
                    )
                    - fixed_injection,
                )
                for forecast_loads in horizon.loads
            )
        lp = HighsLinearModel()
        powers: dict[int, list[int]] = {}
        renewable_closing: dict[int, list[int]] = {}
        energy: dict[int, list[int]] = {}
        charge: dict[int, list[int]] = {}
        discharge: dict[int, list[int]] = {}
        clipping: list[tuple[int, int, float]] = []
        clipping_modes: list[tuple[int, int, float]] = []
        group_ramp = {
            kind: fsum(
                devices.resources[j].ramp_p_mw
                for j in axes
                if devices.resources[j].kind == kind
            )
            for kind in ("wind", "pv")
        }
        for j in axes:
            resource = devices.resources[j]
            p = initial.p_mw[j]
            powers[j] = [lp.var(f"{j}_opening_p", p, p)]
            if resource.kind == "storage":
                opened = initial.storage_energy_mwh[resource.resource_id]
                energy[j] = [lp.var(f"{j}_opening_energy", opened, opened)]
                charge[j] = [lp.var(f"{j}_opening_charge", max(0, -p), max(0, -p))]
                discharge[j] = [lp.var(f"{j}_opening_discharge", max(0, p), max(0, p))]
            else:
                renewable_closing[j] = []

        purchases: list[int] = []
        for minute, (current, following) in enumerate(
            zip(intervals[:-1], intervals[1:], strict=True)
        ):
            at_held_switch = (
                held_switch_period is None or (minute + 1) % held_switch_period == 0
            )
            closing: dict[int, int] = {}
            ramp_movements: dict[str, list[int]] = {"wind": [], "pv": []}
            for j in axes:
                before = powers[j][-1]
                resource = current.resources[j]
                opening_next = following.resources[j]
                command_high = resource.p.high
                next_high = opening_next.p.high
                if observed is not None and resource.kind != "storage":
                    rating = devices.resources[j].p.high
                    command_high = (
                        rating
                        if sampled is not None
                        else min(rating, observed.availability_mw[minute][j])
                    )
                    next_high = min(rating, observed.availability_mw[minute + 1][j])
                can_clip = (
                    allow_capability_drop_at_switch
                    and at_held_switch
                    and resource.kind in ("wind", "pv")
                    and command_high > next_high
                )
                high = command_high if can_clip else min(command_high, next_high)
                if resource.endpoint_p_max_mw is not None:
                    high = min(high, resource.endpoint_p_max_mw)
                low = max(resource.p.low, opening_next.p.low)
                if sampled is not None and resource.kind in ("wind", "pv"):
                    for sample, limit in sampled.renewable_left_limits[minute][j]:
                        fraction = sample * sample_seconds / 60
                        if fraction > 0:
                            high = min(
                                high,
                                (
                                    limit
                                    - (1 - fraction) * lp.lb[before]
                                    + FEEDER_CAPACITY_BOUND_ROUNDOFF_MW
                                )
                                / fraction,
                            )
                after = lp.var(f"{minute}_{j}_p", low, high)
                closing[j] = after
                if j in renewable_closing:
                    renewable_closing[j].append(after)
                opening = after
                if can_clip and high > next_high:
                    opening = lp.var(f"{minute}_{j}_capability", low, next_high)
                    lp.constraint({opening: 1, after: -1}, ub=0, name="capability_drop")
                    lp.constraint(
                        {opening: 1, after: -next_high / high},
                        lb=0,
                        name="capability_clip_hull",
                    )
                    if exact_capability_clipping and next_high > 0:
                        clipped = lp.var(f"{minute}_{j}_clip_mode", 0, 1, integer=True)
                        lp.constraint(
                            {opening: 1, after: -1, clipped: high - next_high},
                            lb=0,
                            name="unclipped_output",
                        )
                        lp.constraint(
                            {opening: 1, clipped: -next_high},
                            lb=0,
                            name="clipped_output",
                        )
                        clipping_modes.append((clipped, opening, next_high))
                    clipping.append((after, opening, next_high))
                powers[j].append(opening)
                restore = 1 - resource.alpha_p
                if (
                    settings.aggregate_renewable_ramp
                    and resource.kind in ramp_movements
                ):
                    change = lp.var(f"{minute}_{j}_ramp", 0, group_ramp[resource.kind])
                    lp.constraint(
                        {after: 1, before: -1, change: -1}, ub=0, name="positive_ramp"
                    )
                    lp.constraint(
                        {before: 1, after: -1, change: -1}, ub=0, name="negative_ramp"
                    )
                    ramp_movements[resource.kind].append(change)
                else:
                    lp.constraint(
                        {after: 1, before: -1},
                        -resource.ramp_p_mw,
                        resource.ramp_p_mw,
                        name="active_ramp",
                    )
                relaxation = (
                    active_settling_resolution(current, resource)
                    if resource.kind != "storage"
                    else 0
                )
                lp.constraint(
                    {after: 1, before: -restore},
                    resource.alpha_p * resource.p.low - relaxation,
                    resource.alpha_p * command_high + relaxation,
                    name="active_command_response",
                )
                if resource.kind != "storage":
                    if sampled is not None:
                        for sample, cap in sampled.renewable_left_limits[minute][j]:
                            fraction = sample * sample_seconds / 60
                            lp.constraint(
                                {before: 1 - fraction, after: fraction},
                                ub=cap,
                                name="sampled_renewable_capacity",
                            )
                    continue
                store = terminal_storage[resource.resource_id]
                charge_before, discharge_before = charge[j][-1], discharge[j][-1]
                throughput_weight = minute_hours * throughput_rate
                endpoint_penalty = (
                    right_weight * throughput_weight
                    if minimize_bill
                    else minute_hours * 0.001
                )
                charging = lp.var(
                    f"{minute}_{j}_charge", 0, -resource.p.low, endpoint_penalty
                )
                discharging = lp.var(
                    f"{minute}_{j}_discharge", 0, resource.p.high, endpoint_penalty
                )
                lp.c[charge_before] += left_weight * throughput_weight
                lp.c[discharge_before] += left_weight * throughput_weight
                charge[j].append(charging)
                discharge[j].append(discharging)
                lp.constraint(
                    {after: 1, charging: 1, discharging: -1},
                    0,
                    0,
                    name="storage_signed_power",
                )
                lower_energy = store.energy_mwh.low + storage_margin_mwh
                upper_energy = store.energy_mwh.high - storage_margin_mwh
                if minute == len(loads) - 1:
                    lower_energy = upper_energy = terminal_mwh[resource.resource_id]
                following_energy = lp.var(
                    f"{minute}_{j}_energy", lower_energy, upper_energy
                )
                lp.constraint(
                    {
                        following_energy: 1,
                        energy[j][-1]: -1,
                        charge_before: -0.5 * minute_hours * store.eta_charge,
                        charging: -0.5 * minute_hours * store.eta_charge,
                        discharge_before: 0.5 * minute_hours / store.eta_discharge,
                        discharging: 0.5 * minute_hours / store.eta_discharge,
                    },
                    0,
                    0,
                    name="storage_energy",
                )
                energy[j].append(following_energy)
            for kind, movements in ramp_movements.items():
                if movements:
                    lp.constraint(
                        dict.fromkeys(movements, 1),
                        ub=group_ramp[kind],
                        name="feeder_renewable_ramp",
                    )
            floor, nominal = loads[minute]
            next_floor = loads[min(minute + 1, len(loads) - 1)][0]
            if sampled is not None:
                for sample, load in sampled.feeder_left_limits[branch][minute]:
                    fraction = sample * sample_seconds / 60
                    scheduled = (1 - fraction) * fixed_power[
                        minute
                    ] + fraction * fixed_power[minute + 1]
                    lp.constraint(
                        {
                            **{powers[j][-2]: 1 - fraction for j in axes},
                            **{closing[j]: fraction for j in axes},
                        },
                        ub=load - fixed_injection - receiving_margin_mw - scheduled,
                        name="sampled_receiving_import",
                    )
                lp.constraint(
                    {powers[j][-1]: 1 for j in axes},
                    ub=sampled.closing_load_mw[branch][minute]
                    - fixed_injection
                    - receiving_margin_mw
                    - fixed_power[minute + 1],
                    name="sampled_boundary_import",
                )
            else:
                lp.constraint(
                    {powers[j][-2]: 1 for j in axes},
                    ub=floor - receiving_margin_mw - fixed_power[minute],
                    name="opening_import",
                )
                if allow_capability_drop_at_switch:
                    lp.constraint(
                        dict.fromkeys(closing.values(), 1),
                        ub=floor - receiving_margin_mw - fixed_power[minute + 1],
                        name="closing_import",
                    )
                lp.constraint(
                    {powers[j][-1]: 1 for j in axes},
                    ub=(
                        next_floor
                        if allow_capability_drop_at_switch
                        else min(floor, next_floor)
                    )
                    - receiving_margin_mw
                    - fixed_power[minute + 1],
                    name="next_opening_import"
                    if allow_capability_drop_at_switch
                    else "closing_import",
                )
            purchase = lp.var(
                f"{minute}_purchase",
                0,
                objective=minute_hours * (prices[minute] if minimize_bill else 1),
            )
            purchases.append(purchase)
            net_nominal = nominal - (
                left_weight * fixed_power[minute]
                + right_weight * fixed_power[minute + 1]
            )
            lp.constraint(
                {
                    purchase: 1,
                    **{powers[j][-2]: left_weight for j in axes},
                    **{closing[j]: right_weight for j in axes},
                },
                net_nominal,
                net_nominal,
                name="matched_clock_purchase",
            )
        for j, sequence in powers.items():
            terminal = terminal_power.get(devices.resources[j].resource_id)
            if terminal is not None:
                lp.constraint(
                    {sequence[-1]: 1}, terminal, terminal, name="terminal_active_mw"
                )
        if branch in purchase_limits:
            lp.constraint(
                dict.fromkeys(purchases, minute_hours),
                ub=purchase_limits[branch],
                name="feeder_purchase_limit_mwh",
            )
        if fix_clipping_modes:
            for mode, _, _ in clipping_modes:
                lp.integrality[mode] = 0
            relaxed = lp.solve(time_limit_seconds=solver_seconds)
            if not relaxed.success or relaxed.x is None:
                raise ValueError(
                    f"feeder {branch} clipping relaxation failed: {relaxed.message}"
                )
            for mode, opening, cap in clipping_modes:
                selected = float(
                    relaxed.x[opening] >= cap - FEEDER_CLIPPING_MODE_COMPARISON_MW
                )
                lp.lb[mode] = lp.ub[mode] = selected
        outcome = lp.solve(
            time_limit_seconds=solver_seconds, mip_gap=FEEDER_ACTIVE_MIP_RELATIVE_GAP
        )
        values = outcome.x
        if not outcome.success or values is None:
            raise ValueError(
                f"feeder {branch} joint active-power plan failed: {outcome.message}"
            )

        stored = {
            devices.resources[j].resource_id: SlotStorageSchedule(
                tuple(
                    float((values[a] + values[b]) / 2)
                    for a, b in zip(rows[:-1], rows[1:], strict=True)
                ),
                tuple(
                    float((values[a] + values[b]) / 2)
                    for a, b in zip(discharge[j][:-1], discharge[j][1:], strict=True)
                ),
                tuple(float(values[k]) for k in energy[j][1:]),
            )
            for j, rows in charge.items()
        }
        results[branch] = FeederActivePlan(
            tuple(float(values[k]) * minute_hours for k in purchases),
            {
                devices.resources[j].resource_id: tuple(
                    float(values[k]) for k in rows[1:]
                )
                for j, rows in powers.items()
                if j not in energy
            },
            {
                devices.resources[j].resource_id: tuple(float(values[k]) for k in rows)
                for j, rows in renewable_closing.items()
            },
            stored,
            {
                devices.resources[j].resource_id: tuple(
                    float(values[k]) for k in powers[j][1:]
                )
                for j in energy
            },
            sum(
                int(values[c] > 1e-7 and values[d] > 1e-7)
                for j, rows in charge.items()
                for c, d in zip(rows[1:], discharge[j][1:], strict=True)
            ),
            max(
                (
                    max(0.0, min(float(values[left]), cap) - float(values[right]))
                    for left, right, cap in clipping
                ),
                default=0.0,
            ),
            len(clipping_modes),
        )
    return results
