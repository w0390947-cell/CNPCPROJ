"""Prepare a linear candidate for an announced change in held load."""

from collections.abc import Callable
from dataclasses import replace
from math import ceil

from oilfield_energy.modules.dispatch.contracts import LinearDispatchInput
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.modules.resources.api import propagate_device_command
from oilfield_energy.modules.resources.contracts import MultiDeviceModel, TubeCommand

from .contracts_unified import UnifiedDomain
from .network import nominal_bus_demands


def nominal_voltage_margin_pu(network: RadialEnvelope) -> float:
    return min(0.0016, (network.voltage_max_pu - network.voltage_min_pu) / 40)


def prepare_load_voltage_solver(
    domain: UnifiedDomain, solve: Callable[[LinearDispatchInput], TubeCommand],
) -> Callable[[LinearDispatchInput], TubeCommand] | None:
    """Shape the candidate's voltage limits before independently certifying its AC path."""
    forecasts = domain.forecasts
    devices = domain.devices
    if (
        domain.research.forecast_interpolation != "hold"
        or not isinstance(devices, MultiDeviceModel)
        or devices.aggregate_q_ramp_mvar <= 0
        or all(a.loads == b.loads for a, b in zip(forecasts, forecasts[1:]))
    ):
        return None
    reactive_range = sum(max(abs(resource.q.low), abs(resource.q.high)) for resource in devices.resources)
    lead = ceil(min(len(forecasts) - 1, reactive_range / devices.aggregate_q_ramp_mvar))
    if lead <= 0:
        return None
    margin = nominal_voltage_margin_pu(domain.network)

    def guarded(inputs: LinearDispatchInput) -> TubeCommand:
        k = inputs.forecast_step
        current = forecasts[k]
        following = next((
            i for i in range(k + 1, min(k + lead + 1, len(forecasts)))
            if forecasts[i].loads != current.loads
        ), None)
        if following is None:
            return solve(inputs)

        endpoint = propagate_device_command(inputs.model, inputs.state, inputs.storage_command)
        current_p, current_q = nominal_bus_demands(domain, endpoint, current)
        next_p, next_q = nominal_bus_demands(domain, endpoint, forecasts[following])
        outgoing = radial_point_observation(domain.network, current_p, current_q)
        incoming = radial_point_observation(domain.network, next_p, next_q)
        changes = tuple(b - a for a, b in zip(outgoing.voltage_pu, incoming.voltage_pu, strict=True))
        rise, drop = max(0.0, max(changes)), max(0.0, -min(changes))
        fraction = (lead + 1 - (following - k)) / lead
        response = inputs.network
        if rise >= drop and rise > 0:
            response = replace(response, voltage_max_pu=response.voltage_max_pu - fraction * (rise + margin))
        elif drop > rise:
            response = replace(response, voltage_min_pu=response.voltage_min_pu + fraction * (drop + margin))
        return solve(replace(inputs, network=response))

    return guarded
