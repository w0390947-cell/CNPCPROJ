"""A retained one-minute plan window and its declared feeder limits."""

from dataclasses import dataclass

from oilfield_energy.modules.resources.contracts import (
    DeviceModel,
    DeviceState,
    TubeCommand,
)

from .contracts_feeder_active import FeederActiveLoad
from .contracts_hourly import StorageEnergyCheckpoint
from .contracts_renewable import RenewablePlanningTopology


@dataclass(frozen=True)
class FeederRedispatchWindow:
    installed: DeviceModel
    topology: RenewablePlanningTopology
    commands: tuple[TubeCommand, ...]
    reference: tuple[DeviceState, ...]
    boundary_models: tuple[DeviceModel, ...]
    loads: tuple[tuple[FeederActiveLoad, ...], ...]
    # Deadline minutes are relative to the window's initial endpoint.
    energy_checkpoints: tuple[StorageEnergyCheckpoint, ...] = ()
