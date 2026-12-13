"""Bind a retained window to the declared forecasts and storage deadlines."""

from oilfield_energy.modules.dispatch.contracts import (
    FeederActiveLoad,
    FeederRedispatchWindow,
    StorageEnergyCheckpoint,
)
from oilfield_energy.modules.resources.contracts import DeviceState, TubeCommand

from .contracts_unified import UnifiedDomain
from .network import device_model_at, feeder_planning_topology, forecast_at


def prepare_feeder_redispatch_window(
    domain: UnifiedDomain,
    start: int,
    commands: tuple[TubeCommand, ...],
    reference: tuple[DeviceState, ...],
) -> FeederRedispatchWindow:
    stop = start + len(commands)
    if (
        not 0 <= start < stop < len(domain.forecasts)
        or len(reference) != len(commands) + 1
        or not domain.research.check_finite_load_switch
        or domain.research.forecast_interpolation != "hold"
        or domain.devices.step_minutes != 1
    ):
        raise ValueError(
            "redispatch requires a held reference window and a following minute"
        )
    schedule = domain.protected_energy_schedule
    checkpoints = tuple(
        StorageEnergyCheckpoint(
            row.storage_id, row.minute - start, row.low_mwh, row.high_mwh
        )
        for row in (schedule.checkpoints if schedule is not None else ())
        if start <= row.minute <= stop
    ) + tuple(
        StorageEnergyCheckpoint(
            task.resource_id,
            task.deadline_step - start,
            task.energy_mwh.low,
            task.energy_mwh.high,
        )
        for task in domain.energy_tasks
        if task.resource_id is not None and start <= task.deadline_step <= stop
    )
    return FeederRedispatchWindow(
        installed=domain.devices,
        topology=feeder_planning_topology(domain.network),
        commands=commands,
        reference=reference,
        boundary_models=tuple(
            device_model_at(domain, k) for k in range(start, stop + 1)
        ),
        loads=tuple(
            tuple(
                FeederActiveLoad(row.bus, row.p_mw.low, row.p_mw.high)
                for row in forecast_at(domain, k).loads
            )
            for k in range(start, stop)
        ),
        energy_checkpoints=checkpoints,
    )
