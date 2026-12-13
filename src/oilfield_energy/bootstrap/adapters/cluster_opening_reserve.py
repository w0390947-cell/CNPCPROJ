"""Propose voltage and PF margins from the regional opening and published load bands."""

from dataclasses import replace
from math import acos, tan

from oilfield_energy.modules.dispatch.contracts import IntervalNetworkReserve
from oilfield_energy.modules.power_flow.api import (
    certify_sampled_ac_window,
    radial_point_observation,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import DeviceState
from oilfield_energy.workflows.cluster_execution.contracts import ClusterRegionDomain


def opening_reserve(
    region: ClusterRegionDomain,
    state: DeviceState,
    minute: int,
    duration: int,
    load_p: tuple[float, ...],
    load_q: tuple[float, ...],
    original: IntervalNetworkReserve,
) -> IntervalNetworkReserve:
    """Estimate how much the AC solution moves at fixed current injections.

    These offsets guide the first proposal only. They never certify the next
    dispatch, which still needs replay at the selected device powers.
    """
    grid = region.network
    if duration < 2:
        return original
    p = [0.0] * len(grid.buses)
    q = p.copy()
    for device, active, reactive in zip(region.devices.resources, state.p_mw, state.q_mvar, strict=True):
        idx = grid.buses.index(device.bus)
        p[idx] += active
        q[idx] += reactive
    forecasts = region.forecasts[minute:minute + duration]
    if len(forecasts) != duration:
        return original

    def subtract(row: tuple[PowerInterval, ...], powers: list[float]) -> tuple[PowerInterval, ...]:
        return tuple(PowerInterval(low=x.low - y, high=x.high - y) for x, y in zip(row, powers, strict=True))

    try:
        current = radial_point_observation(
            grid, tuple(x - y for x, y in zip(load_p, p, strict=True)),
            tuple(x - y for x, y in zip(load_q, q, strict=True)),
        )
        band = certify_sampled_ac_window(
            grid, tuple(subtract(f.load_p_mw, p) for f in forecasts),
            tuple(subtract(f.load_q_mvar, q) for f in forecasts),
        )
    except (ArithmeticError, ValueError):
        return original
    if not band.voltage_bounds:
        return original
    low: list[float] = []
    high: list[float] = []
    for i, (v, box) in enumerate(zip(current.voltage_pu, band.voltage_bounds, strict=True)):
        low.append(max(
            original.voltage_low_pu[i] if original.voltage_low_pu else 0.0,
            v - box.low if i != grid.slack else 0.0,
        ))
        high.append(max(
            original.voltage_high_pu[i] if original.voltage_high_pu else 0.0,
            box.high - v if i != grid.slack else 0.0,
        ))
    if max(low) + max(high) >= grid.voltage_max_pu - grid.voltage_min_pu:
        return original
    result = replace(original, voltage_low_pu=tuple(low), voltage_high_pu=tuple(high))
    if band.pcc_p_mw is None or band.pcc_q_mvar is None or not grid.enforce_power_factor:
        return result
    shift = tan(acos(grid.pf_min)) * (current.pcc_p_mw - band.pcc_p_mw.low)
    return replace(
        result,
        pf_positive_mvar=max(original.pf_positive_mvar, band.pcc_q_mvar.high - current.pcc_q_mvar + shift),
        pf_negative_mvar=max(original.pf_negative_mvar, current.pcc_q_mvar - band.pcc_q_mvar.low + shift),
    )
