"""Prepare a feeder planning horizon from the published single-fleet forecast."""

from oilfield_energy.modules.dispatch.contracts import (
    FeederActiveHorizon,
    FeederActiveLoad,
)
from oilfield_energy.modules.resources.contracts import MultiDeviceModel

from .contracts_unified import UnifiedDomain
from .network import device_model_at, feeder_planning_topology


def prepare_feeder_active_horizon(domain: UnifiedDomain) -> FeederActiveHorizon:
    if (
        not isinstance(domain.devices, MultiDeviceModel)
        or domain.devices.step_minutes != 1
        or domain.research.forecast_interpolation != "hold"
        or not domain.research.check_finite_load_switch
    ):
        raise ValueError(
            "joint planning requires a one-minute model with held load switches"
        )
    rates = domain.economic_rates
    return FeederActiveHorizon(
        topology=feeder_planning_topology(domain.network),
        devices=domain.devices,
        minute_models=tuple(
            device_model_at(domain, t) for t in range(len(domain.forecasts) + 1)
        ),
        loads=tuple(
            tuple(
                FeederActiveLoad(load.bus, load.p_mw.low, load.p_mw.high)
                for load in row.loads
            )
            for row in domain.forecasts
        ),
        prices_cny_per_mwh=domain.economic_prices_cny_per_mwh,
        storage_throughput_cny_per_mwh=(
            rates.storage_throughput_cny_per_mwh if rates else None
        ),
    )
