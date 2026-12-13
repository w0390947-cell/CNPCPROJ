"""Construct a renewable redistribution candidate from one regional start state."""

from fractions import Fraction
from math import fsum, isfinite

import numpy as np
from numpy.typing import NDArray

from oilfield_energy.kernel.enclosures import lower, sqrt_bounds, upper
from oilfield_energy.modules.dispatch.highs import HighsLinearModel
from oilfield_energy.modules.resources.api import (
    active_settling_resolution,
    propagate_device_command,
)
from oilfield_energy.modules.resources.contracts import DeviceBox, DeviceState, TubeCommand
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from oilfield_energy.workflows.cluster_execution.contracts import ClusterRegionDomain

from .replay_single_linear import downstream_buses


def limit_renewable_return_ramp(
    region: ClusterRegionDomain, minute: int, opening: DeviceBox, command: TubeCommand
) -> TubeCommand:
    """Limit attempted renewable return movement across the full opening box."""
    model = cluster_model_at(region, minute)
    active = list(command.p_mw)
    for i, (device, power) in enumerate(zip(model.resources, opening.p_mw, strict=True)):
        if device.kind not in ("wind", "pv"):
            continue
        reserve = active_settling_resolution(model, device)
        change = max(0.0, 0.98 * device.ramp_p_mw - reserve) / device.alpha_p
        low, high = max(device.p.low, power.high - change), min(device.p.high, power.low + change)
        if low > high:
            raise ValueError(f"no renewable ramp return for {device.resource_id}")
        active[i] = min(high, max(low, active[i]))
    return TubeCommand(p_mw=tuple(active), q_mvar=command.q_mvar)


def redistribute_renewable_command(
    region: ClusterRegionDomain,
    state: DeviceState,
    reference: TubeCommand,
    minute: int,
    margin_mw: float,
    *,
    feeder_margins_mw: dict[int, float] | None = None,
) -> TubeCommand:
    """Use HiGHS to prioritize feeder import, retained output and command movement.

    This only constructs a candidate. The joint AC and device certifier still
    determines whether the complete command can be used in the bridge.
    """
    model = cluster_model_at(region, minute)
    following = cluster_model_at(region, minute + 1)
    reference_end = propagate_device_command(model, state, reference)
    before, after = (
        region.forecasts[minute],
        region.forecasts[min(minute + 1, len(region.forecasts) - 1)],
    )
    network = region.network
    feeder_margins = feeder_margins_mw or {}
    if any(
        not 0 <= index < len(network.branches)
        or network.branches[index].parent != network.slack
        or not isfinite(margin)
        or margin < margin_mw
        for index, margin in feeder_margins.items()
    ):
        raise ValueError("receiving overrides must raise the margin on declared root branches")
    coordinates = tuple(network.buses.index(device.bus) for device in model.resources)
    if network.slack in coordinates:
        raise ValueError("redistribution requires all controlled resources below root feeders")

    program = HighsLinearModel()
    endpoints: dict[int, int] = {}
    command_limits: dict[int, tuple[float, float]] = {}
    deviations: list[int] = []
    for i, device in enumerate(model.resources):
        if device.kind not in ("wind", "pv"):
            continue
        previous = state.p_mw[i]
        alpha = device.alpha_p
        residual = (1 - alpha) * previous
        q = max(abs(state.q_mvar[i]), abs(reference.q_mvar[i]))
        capacity = lower(
            sqrt_bounds(max(Fraction(0), Fraction(device.s_mva) ** 2 - Fraction(q) ** 2))[0]
        )
        command_low = max(device.p.low, previous - 0.98 * device.ramp_p_mw / alpha)
        command_high = min(device.p.high, capacity, previous + 0.98 * device.ramp_p_mw / alpha)
        if device.q_over_p is not None and q:
            if not device.q_over_p:
                raise ValueError(f"fixed Q exceeds the device Q/P ratio for {device.resource_id}")
            command_low = max(command_low, upper(Fraction(q) / Fraction(device.q_over_p)))
        next_power = following.resources[i].p
        settling_reserve = (
            min(
                1.2 * active_settling_resolution(model, device),
                (next_power.high - next_power.low) / 50,
            )
            if alpha < 1 and command_high > next_power.high
            else 0.0
        )
        low = max(next_power.low, residual + alpha * command_low)
        high = min(next_power.high - settling_reserve, capacity, residual + alpha * command_high)
        if low > high:
            raise ValueError(f"no renewable endpoint range for {device.resource_id}")
        endpoint = program.var(f"power:{device.resource_id}", low, high)
        deviation = program.var(f"movement:{device.resource_id}", 0)
        reference_p = reference_end.p_mw[i]
        program.constraint({endpoint: 1, deviation: -1}, ub=reference_p)
        program.constraint({endpoint: -1, deviation: -1}, ub=-reference_p)
        endpoints[i] = endpoint
        command_limits[i] = command_low, command_high
        deviations.append(deviation)
    if not endpoints:
        return reference

    shortfalls: list[int] = []
    subtrees = downstream_buses(network)
    for line, branch in enumerate(network.branches):
        if branch.parent != network.slack:
            continue
        buses = subtrees[line]
        load = min(
            fsum(before.load_p_mw[i].low for i in buses),
            fsum(after.load_p_mw[i].low for i in buses),
        )
        fixed = fsum(
            value
            for i, value in enumerate(reference_end.p_mw)
            if i not in endpoints and coordinates[i] in buses
        )
        shortfall = program.var(f"receiving_shortfall:{line}", 0)
        terms = {v: 1.0 for i, v in endpoints.items() if coordinates[i] in buses}
        terms[shortfall] = -1.0
        program.constraint(terms, ub=load - fixed - feeder_margins.get(line, margin_mw))
        shortfalls.append(shortfall)

    requested_total = fsum(reference_end.p_mw[i] for i in endpoints)
    total_deviation = program.var("total_renewable_deviation", 0)
    program.constraint(
        {**{v: 1.0 for v in endpoints.values()}, total_deviation: -1},
        ub=requested_total,
    )
    program.constraint(
        {**{v: -1.0 for v in endpoints.values()}, total_deviation: -1},
        ub=-requested_total,
    )

    def solve_priority(priority: tuple[int, ...]) -> NDArray[np.float64]:
        program.c = [float(i in priority) for i in range(len(program.names))]
        outcome = program.solve(time_limit_seconds=2)
        values = outcome.x
        if not outcome.success or values is None:
            raise ValueError(f"redistribution LP: {outcome.message}")
        return values

    for priority in (tuple(shortfalls), (total_deviation,)):
        values = solve_priority(priority)
        optimum = fsum(float(values[i]) for i in priority)
        program.constraint({i: 1 for i in priority}, ub=optimum + 1e-8)

    values = solve_priority(tuple(deviations))
    active = list(reference.p_mw)
    for i, v in endpoints.items():
        alpha = model.resources[i].alpha_p
        lo, hi = command_limits[i]
        setpoint = (float(values[v]) - (1 - alpha) * state.p_mw[i]) / alpha
        active[i] = min(hi, max(lo, setpoint))
    return TubeCommand(p_mw=tuple(active), q_mvar=reference.q_mvar)
