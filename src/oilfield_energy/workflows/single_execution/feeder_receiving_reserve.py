"""Prepare feeder receiving headroom from forecast loads and the PCS schedule."""

from collections.abc import Mapping
from math import fsum

from oilfield_energy.modules.power_flow.api import downstream_buses
from oilfield_energy.modules.resources.api import (
    propagate_device_command,
    total_power_before_braking,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)

from .contracts_unified import UnifiedDomain
from .network import device_model_at


def load_switch_incomer_floors(
    domain: UnifiedDomain, base: tuple[tuple[int, float], ...]
) -> dict[int, tuple[tuple[int, float], ...]]:
    """Reserve the local drop in demand at the next held-load switch."""
    subtrees = downstream_buses(domain.network)
    axes = tuple(
        frozenset(domain.network.buses[i] for i in subtrees[index]) for index, _ in base
    )
    scheduled: dict[int, tuple[tuple[int, float], ...]] = {}
    for step, (first, second) in enumerate(
        zip(domain.forecasts[:-1], domain.forecasts[1:])
    ):
        if first.loads == second.loads:
            continue
        left = {load.bus: load.p_mw for load in first.loads}
        right = {load.bus: load.p_mw for load in second.loads}
        candidates: list[tuple[int, float]] = []
        for (index, floor), buses in zip(base, axes, strict=True):
            outgoing = fsum((left[bus].low + left[bus].high) / 2 for bus in buses)
            incoming = fsum((right[bus].low + right[bus].high) / 2 for bus in buses)
            if outgoing > incoming:
                floor += outgoing - fsum(right[bus].low for bus in buses)
            candidates.append((index, floor))
        if tuple(candidates) != base:
            scheduled[step] = tuple(candidates)
    return scheduled


def anticipated_incomer_floors(
    domain: UnifiedDomain,
    initial: MultiDeviceState,
    storage_commands: Mapping[str, tuple[float, ...]],
    roots: tuple[tuple[int, float], ...],
    maximum_drop_mw: float,
    maximum_drop_overrides: Mapping[int, float] | None = None,
    load_switch_floors: Mapping[int, tuple[tuple[int, float], ...]] | None = None,
    *,
    device_braking: bool = False,
    include_load_uncertainty: bool = False,
) -> tuple[tuple[tuple[int, float], ...], ...]:
    """Raise candidate floors ahead of a drop in load less scheduled PCS injection."""
    devices = domain.devices
    if not isinstance(devices, MultiDeviceModel):
        raise ValueError("reserve projection requires individual storage")
    axes = tuple(
        i for i, resource in enumerate(devices.resources) if resource.kind == "storage"
    )
    coordinates = tuple(
        domain.network.buses.index(devices.resources[i].bus) for i in axes
    )
    model = devices.model_copy(
        update={"resources": tuple(devices.resources[i] for i in axes)}
    )
    state = MultiDeviceState(
        p_mw=tuple(initial.p_mw[i] for i in axes),
        q_mvar=tuple(initial.q_mvar[i] for i in axes),
        storage_energy_mwh=initial.storage_energy_mwh,
    )
    subtrees = downstream_buses(domain.network)
    load_indices = tuple(
        frozenset(domain.network.buses[i] for i in subtrees[branch])
        for branch, _ in roots
    )
    storage_indices = tuple(
        tuple(i for i, bus in enumerate(coordinates) if bus in subtrees[branch])
        for branch, _ in roots
    )
    trajectories: list[list[float]] = [[] for _ in roots]
    load_uncertainty: list[list[float]] = [[] for _ in roots]
    for minute, first in enumerate(domain.forecasts):
        last = domain.forecasts[min(minute + 1, len(domain.forecasts) - 1)]
        state = propagate_device_command(
            model,
            state,
            TubeCommand(
                p_mw=tuple(
                    storage_commands[r.resource_id][minute] for r in model.resources
                ),
                q_mvar=state.q_mvar,
            ),
        )
        if (
            domain.research.within_step_disturbance == "zero_order_hold"
            or domain.research.check_finite_load_switch
        ):
            last = first
        last_loads = {load.bus: load.p_mw for load in last.loads}
        for buses, pcs, trajectory, uncertainty in zip(
            load_indices, storage_indices, trajectories, load_uncertainty, strict=True
        ):
            bands = tuple(
                (
                    min(load.p_mw.low, last_loads[load.bus].low),
                    max(load.p_mw.high, last_loads[load.bus].high),
                )
                for load in first.loads
                if load.bus in buses
            )
            nominal = fsum((low + high) / 2 for low, high in bands)
            trajectory.append(nominal - fsum(state.p_mw[i] for i in pcs))
            uncertainty.append(fsum((high - low) / 2 for low, high in bands))
    reserve_axes: list[tuple[float, ...]] = []
    overrides = maximum_drop_overrides or {}
    models = (
        tuple(device_model_at(domain, k) for k in range(len(domain.forecasts)))
        if device_braking
        else ()
    )
    for axis, (trajectory, (branch, floor)) in enumerate(
        zip(trajectories, roots, strict=True)
    ):
        drop = overrides.get(branch, maximum_drop_mw)
        buses = load_indices[axis]
        renewable_indices = tuple(
            j
            for j, resource in enumerate(devices.resources)
            if resource.bus in buses and resource.kind in ("wind", "pv")
        )
        switch_minima = {
            minute: values[axis][1]
            for minute, values in (load_switch_floors or {}).items()
        }

        def required_floor(minute: int) -> float:
            load_reserve = (
                load_uncertainty[axis][minute] if include_load_uncertainty else 0.0
            )
            return max(switch_minima.get(minute, floor), floor + load_reserve)

        terminal_floor = required_floor(len(trajectory) - 1)
        reachable = trajectory[-1] - (terminal_floor - floor)
        floors = [terminal_floor]
        for minute in range(len(trajectory) - 2, -1, -1):
            demand = trajectory[minute]
            extra = required_floor(minute) - floor
            before_braking = (
                total_power_before_braking(
                    tuple(models[minute + 1].resources[j] for j in renewable_indices),
                    reachable,
                )
                if device_braking
                else reachable + drop
            )
            reachable = min(demand - extra, before_braking)
            floors.append(floor + (demand - reachable))
        reserve_axes.append(tuple(reversed(floors)))
    return tuple(
        tuple((branch, value) for (branch, _), value in zip(roots, floors, strict=True))
        for floors in zip(*reserve_axes, strict=True)
    )
