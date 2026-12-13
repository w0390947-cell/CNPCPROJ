"""Build same-cycle Shancheng setpoints and check individual and joint limits."""

from __future__ import annotations

from dataclasses import dataclass

from .application_active_dispatch import allocate_wind_storage_target, wind_storage_target_bounds
from .contracts import StorageActiveCapability, WindActiveState
from .contracts_shancheng import (
    SHANCHENG_POWER_TOLERANCE,
    ActiveMarginReporting,
    ShanchengCapabilityReport,
    ShanchengControlConfig,
    ShanchengControlMode,
    ShanchengSetpoints,
    ShanchengTelemetry,
    WindSetpoint,
)


def _storage_capabilities(
    telemetry: ShanchengTelemetry,
) -> tuple[float, float, float]:
    storage = telemetry.storage
    if not storage.available:
        return 0.0, 0.0, 0.0
    dt_hours = telemetry.step_minutes / 60.0
    charge = min(
        storage.charge_power_max_mw,
        max(0.0, storage.energy_max_mwh - storage.energy_mwh)
        / (storage.charge_efficiency * dt_hours),
    )
    discharge = min(
        storage.discharge_power_max_mw,
        max(0.0, storage.energy_mwh - storage.energy_min_mwh)
        * storage.discharge_efficiency
        / dt_hours,
    )
    transition_down = max(0.0, storage.active_power_mw + charge)
    return charge, discharge, transition_down


def calculate_shancheng_capabilities(
    telemetry: ShanchengTelemetry,
    config: ShanchengControlConfig | None = None,
) -> ShanchengCapabilityReport:
    cfg = config or ShanchengControlConfig()
    active_valid = telemetry.active_measurements_valid
    reactive_valid = telemetry.reactive_measurements_valid
    invalid_reasons: list[str] = []
    for item in telemetry.wind_turbines:
        if not item.active_measurements_valid:
            invalid_reasons.append(f"WIND_ACTIVE_INVALID:{item.name}")
        if not item.reactive_measurements_valid:
            invalid_reasons.append(f"WIND_REACTIVE_INVALID:{item.name}")
    if not telemetry.storage.active_measurements_valid:
        invalid_reasons.append("STORAGE_ACTIVE_INVALID")
    if not telemetry.svg.reactive_measurements_valid:
        invalid_reasons.append("SVG_REACTIVE_INVALID")
    healthy_wind = [item for item in telemetry.wind_turbines if item.status.available]
    wind_p_down = sum(item.active_power_mw for item in healthy_wind)
    wind_p_up = sum(
        max(0.0, item.available_active_power_mw - item.active_power_mw) for item in healthy_wind
    )
    wind_q_up = sum(
        max(0.0, cfg.wind_reactive_ratio * item.active_power_mw - item.reactive_power_mvar)
        for item in healthy_wind
    )
    wind_q_down = sum(
        max(0.0, cfg.wind_reactive_ratio * item.active_power_mw + item.reactive_power_mvar)
        for item in healthy_wind
    )
    svg_q = telemetry.svg.reactive_power_mvar
    if telemetry.svg.status.available:
        svg_q_up = max(0.0, cfg.svg_dispatch_limit_mvar - svg_q)
        svg_q_down = max(0.0, cfg.svg_dispatch_limit_mvar + svg_q)
    else:
        svg_q_up = svg_q_down = 0.0

    charge, discharge, transition_down = _storage_capabilities(telemetry)
    reported_down = (
        wind_p_down
        if cfg.active_margin_reporting is ActiveMarginReporting.WIND_ONLY
        else wind_p_down + transition_down
    )
    current_q = sum(item.reactive_power_mvar for item in telemetry.wind_turbines) + svg_q
    if not active_valid:
        wind_p_down = wind_p_up = 0.0
        charge = discharge = transition_down = 0.0
        dispatch_down = dispatch_up = reported_down = 0.0
        minimum_active = maximum_active = None
    else:
        wind_states, storage_capability = _active_dispatch_inputs(telemetry, cfg)
        minimum_active, maximum_active = wind_storage_target_bounds(wind_states, storage_capability)
        baseline = sum(item.active_power_mw for item in telemetry.wind_turbines)
        baseline += 0.0 if telemetry.storage.available else telemetry.storage.active_power_mw
        dispatch_down = max(0.0, baseline - minimum_active)
        dispatch_up = max(0.0, maximum_active - baseline)
    if not reactive_valid:
        wind_q_up = wind_q_down = 0.0
        svg_q_up = svg_q_down = 0.0
        minimum_reactive = maximum_reactive = None
    else:
        minimum_reactive = current_q - wind_q_down - svg_q_down
        maximum_reactive = current_q + wind_q_up + svg_q_up
    return ShanchengCapabilityReport(
        active_valid=active_valid,
        reactive_valid=reactive_valid,
        joint_pq_valid=active_valid and reactive_valid,
        wind_active_down_mw=wind_p_down,
        wind_active_up_mw=wind_p_up,
        storage_charge_capability_mw=charge,
        storage_transition_down_mw=transition_down,
        storage_discharge_capability_mw=discharge,
        dispatch_active_down_mw=dispatch_down,
        dispatch_active_up_mw=dispatch_up,
        reported_active_down_mw=reported_down,
        wind_reactive_up_mvar=wind_q_up,
        wind_reactive_down_mvar=wind_q_down,
        svg_reactive_up_mvar=svg_q_up,
        svg_reactive_down_mvar=svg_q_down,
        reactive_up_mvar=wind_q_up + svg_q_up,
        reactive_down_mvar=wind_q_down + svg_q_down,
        minimum_active_target_mw=minimum_active,
        maximum_active_target_mw=maximum_active,
        minimum_reactive_target_mvar=minimum_reactive,
        maximum_reactive_target_mvar=maximum_reactive,
        invalid_reasons=tuple(dict.fromkeys(invalid_reasons)),
    )


def _proportional_allocation(request: float, capacities: list[float]) -> list[float]:
    allocation = [0.0 for _ in capacities]
    remaining = max(0.0, request)
    active = {
        index for index, capacity in enumerate(capacities) if capacity > SHANCHENG_POWER_TOLERANCE
    }
    while remaining > SHANCHENG_POWER_TOLERANCE and active:
        total_capacity = sum(capacities[index] - allocation[index] for index in active)
        if total_capacity <= SHANCHENG_POWER_TOLERANCE:
            break
        consumed = 0.0
        for index in tuple(active):
            headroom = capacities[index] - allocation[index]
            share = min(headroom, remaining * headroom / total_capacity)
            allocation[index] += share
            consumed += share
            if headroom - share <= SHANCHENG_POWER_TOLERANCE:
                active.discard(index)
        if consumed <= SHANCHENG_POWER_TOLERANCE:
            break
        remaining -= consumed
    return allocation


def _in_window(hour: float, start: float, end: float) -> bool:
    return start <= hour < end


def local_shancheng_setpoints(
    telemetry: ShanchengTelemetry,
    config: ShanchengControlConfig | None = None,
) -> ShanchengSetpoints:
    cfg = config or ShanchengControlConfig()
    wind = tuple(
        WindSetpoint(
            name=item.name,
            active_power_mw=(
                item.available_active_power_mw
                if item.status.available and item.active_measurements_valid
                else None
            ),
            reactive_power_mvar=None,
        )
        for item in telemetry.wind_turbines
    )
    storage = telemetry.storage
    storage_p: float | None
    if not storage.available or not storage.active_measurements_valid:
        storage_p = None
    elif _in_window(telemetry.clock_hour, cfg.local_charge_start_hour, cfg.local_charge_end_hour):
        charge, _, _ = _storage_capabilities(telemetry)
        storage_p = -min(cfg.local_charge_power_mw, charge)
    elif _in_window(
        telemetry.clock_hour,
        cfg.local_discharge_start_hour,
        cfg.local_discharge_end_hour,
    ):
        remaining_hours = cfg.local_discharge_end_hour - telemetry.clock_hour
        dischargeable_output_mwh = max(0.0, storage.energy_mwh - storage.energy_min_mwh)
        if cfg.local_discharge_accounts_for_efficiency:
            dischargeable_output_mwh *= storage.discharge_efficiency
        _, interval_discharge, _ = _storage_capabilities(telemetry)
        storage_p = min(
            storage.discharge_power_max_mw,
            dischargeable_output_mwh / remaining_hours,
            interval_discharge,
        )
    else:
        storage_p = 0.0

    svg_q = (
        cfg.local_svg_capacitive_mvar
        if (telemetry.svg.status.available and telemetry.svg.reactive_measurements_valid)
        else None
    )
    storage_q_available = (
        storage.available and storage.status_validity.valid and storage.interlocks_validity.valid
    )
    return ShanchengSetpoints(
        wind=wind,
        storage_active_power_mw=storage_p,
        storage_reactive_power_mvar=0.0 if storage_q_available else None,
        svg_capacitive_reactive_power_mvar=svg_q,
    )


def _active_dispatch_inputs(
    telemetry: ShanchengTelemetry,
    config: ShanchengControlConfig,
) -> tuple[tuple[WindActiveState, ...], StorageActiveCapability]:
    """Translate validated legacy telemetry without changing measured facts."""
    charge, discharge, _ = _storage_capabilities(telemetry)
    return (
        tuple(
            WindActiveState(
                item.name,
                item.active_power_mw,
                item.available_active_power_mw,
                item.status.available,
            )
            for item in telemetry.wind_turbines
        ),
        StorageActiveCapability(
            telemetry.storage.active_power_mw,
            telemetry.storage.available,
            charge,
            discharge if config.allow_storage_discharge_for_upward_dispatch else 0.0,
        ),
    )


def _active_decomposition(
    telemetry: ShanchengTelemetry,
    target_mw: float,
    config: ShanchengControlConfig,
    capabilities: ShanchengCapabilityReport,
) -> tuple[tuple[float | None, ...], float | None] | None:
    if not capabilities.active_valid:
        return None
    wind_states, storage_capability = _active_dispatch_inputs(telemetry, config)
    proposal = allocate_wind_storage_target(
        wind_states,
        storage_capability,
        target_mw,
        deadband_mw=config.active_deadband_mw,
    )
    if proposal is None:
        return None
    targets = {item.resource_id: item.target_mw for item in proposal.wind}
    return (
        tuple(targets[item.name] for item in telemetry.wind_turbines),
        proposal.storage_target_mw,
    )


def _reactive_decomposition(
    telemetry: ShanchengTelemetry,
    target_mvar: float,
    config: ShanchengControlConfig,
    effective_wind_active_mw: tuple[float, ...],
) -> tuple[tuple[float | None, ...], float | None] | None:
    if len(effective_wind_active_mw) != len(telemetry.wind_turbines):
        raise ValueError("effective wind active vector has the wrong length")

    wind_targets: list[float | None] = []
    wind_lower: list[float] = []
    wind_upper: list[float] = []
    fixed_total = 0.0
    for item, effective_p in zip(telemetry.wind_turbines, effective_wind_active_mw, strict=True):
        q_limit = config.wind_reactive_ratio * max(0.0, effective_p)
        if item.status.available:
            wind_lower.append(-q_limit)
            wind_upper.append(q_limit)
            wind_targets.append(min(q_limit, max(-q_limit, item.reactive_power_mvar)))
        else:
            wind_lower.append(0.0)
            wind_upper.append(0.0)
            wind_targets.append(None)
            fixed_total += item.reactive_power_mvar

    svg_available = telemetry.svg.status.available
    if svg_available:
        svg_lower = -config.svg_dispatch_limit_mvar
        svg_upper = config.svg_dispatch_limit_mvar
        svg_target: float | None = min(svg_upper, max(svg_lower, telemetry.svg.reactive_power_mvar))
    else:
        svg_lower = svg_upper = 0.0
        svg_target = None
        fixed_total += telemetry.svg.reactive_power_mvar

    minimum = fixed_total + sum(wind_lower) + svg_lower
    maximum = fixed_total + sum(wind_upper) + svg_upper
    if target_mvar < minimum - SHANCHENG_POWER_TOLERANCE:
        return None
    if target_mvar > maximum + SHANCHENG_POWER_TOLERANCE:
        return None

    base_total = fixed_total + sum(value for value in wind_targets if value is not None)
    if svg_target is not None:
        base_total += svg_target
    delta = target_mvar - base_total
    if delta > config.reactive_deadband_mvar:
        svg_increase = 0.0
        if svg_target is not None:
            svg_increase = min(delta, svg_upper - svg_target)
            svg_target += svg_increase
        remaining = delta - svg_increase
        capacities = [
            upper - value if value is not None else 0.0
            for upper, value in zip(wind_upper, wind_targets, strict=True)
        ]
        increases = _proportional_allocation(remaining, capacities)
        for index, increase in enumerate(increases):
            target = wind_targets[index]
            if target is not None:
                wind_targets[index] = target + increase
    elif delta < -config.reactive_deadband_mvar:
        request = -delta
        capacities = [
            value - lower if value is not None else 0.0
            for lower, value in zip(wind_lower, wind_targets, strict=True)
        ]
        reductions = _proportional_allocation(request, capacities)
        for index, reduction in enumerate(reductions):
            target = wind_targets[index]
            if target is not None:
                wind_targets[index] = target - reduction
        remaining = request - sum(reductions)
        if svg_target is not None:
            svg_target -= min(remaining, svg_target - svg_lower)

    return tuple(wind_targets), svg_target


@dataclass
class ChannelRuntime:
    state: ShanchengControlMode = ShanchengControlMode.LOCAL
    target: float | None = None
    suspended_target: float | None = None
    accepted_at: float | None = None
    deadline: float | None = None


@dataclass(frozen=True)
class ControlPlan:
    setpoints: ShanchengSetpoints
    active_feasible: bool
    reactive_feasible: bool
    joint_feasible: bool

    @property
    def feasible(self) -> bool:
        return self.active_feasible and self.reactive_feasible and self.joint_feasible


def channel_emits(state: ShanchengControlMode) -> bool:
    return state in (
        ShanchengControlMode.LOCAL,
        ShanchengControlMode.DISPATCH_TRACKING,
    )


def build_control_plan(
    telemetry: ShanchengTelemetry,
    config: ShanchengControlConfig,
    capabilities: ShanchengCapabilityReport,
    active: ChannelRuntime,
    reactive: ChannelRuntime,
) -> ControlPlan:
    local = local_shancheng_setpoints(telemetry, config)
    active_ok = True
    reactive_ok = True

    if active.state is ShanchengControlMode.LOCAL:
        wind_p = tuple(item.active_power_mw for item in local.wind)
        storage_p = local.storage_active_power_mw
        active_ok = capabilities.active_valid
    elif active.state is ShanchengControlMode.DISPATCH_TRACKING:
        proposal = (
            _active_decomposition(telemetry, active.target, config, capabilities)
            if capabilities.active_valid and active.target is not None
            else None
        )
        active_ok = proposal is not None
        if proposal is None:
            wind_p = tuple(None for _ in telemetry.wind_turbines)
            storage_p = None
        else:
            wind_p, storage_p = proposal
    else:
        wind_p = tuple(None for _ in telemetry.wind_turbines)
        storage_p = None

    effective_p = tuple(
        min(item.active_power_mw, command_p) if command_p is not None else item.active_power_mw
        for item, command_p in zip(telemetry.wind_turbines, wind_p, strict=True)
    )

    if reactive.state is ShanchengControlMode.LOCAL:
        wind_q = tuple(item.reactive_power_mvar for item in local.wind)
        storage_q = local.storage_reactive_power_mvar
        svg_q = local.svg_capacitive_reactive_power_mvar
        reactive_ok = capabilities.reactive_valid
    elif reactive.state is ShanchengControlMode.DISPATCH_TRACKING:
        proposal = (
            _reactive_decomposition(telemetry, reactive.target, config, effective_p)
            if capabilities.reactive_valid and reactive.target is not None
            else None
        )
        reactive_ok = proposal is not None
        if proposal is None:
            wind_q = tuple(None for _ in telemetry.wind_turbines)
            svg_q = None
        else:
            wind_q, svg_q = proposal
        storage_q = (
            0.0
            if (
                telemetry.storage.available
                and telemetry.storage.status_validity.valid
                and telemetry.storage.interlocks_validity.valid
            )
            else None
        )
    else:
        wind_q = tuple(None for _ in telemetry.wind_turbines)
        storage_q = None
        svg_q = None

    setpoints = ShanchengSetpoints(
        wind=tuple(
            WindSetpoint(item.name, p_value, q_value)
            for item, p_value, q_value in zip(telemetry.wind_turbines, wind_p, wind_q, strict=True)
        ),
        storage_active_power_mw=storage_p,
        storage_reactive_power_mvar=storage_q,
        svg_capacitive_reactive_power_mvar=svg_q,
    )

    joint_needed = channel_emits(active.state) or channel_emits(reactive.state)
    joint_ok = True
    if joint_needed:
        for item, p_effective, q_command in zip(
            telemetry.wind_turbines, effective_p, wind_q, strict=True
        ):
            q_effective = item.reactive_power_mvar if q_command is None else q_command
            q_limit = config.wind_reactive_ratio * p_effective
            if abs(q_effective) > q_limit + SHANCHENG_POWER_TOLERANCE:
                joint_ok = False
                break
    return ControlPlan(setpoints, active_ok, reactive_ok, joint_ok)
