"""Prepared fleet inputs, immutable asset identities, and the accepted simulation input union."""

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from oilfield_energy.modules.studies.contracts import (
    DeviceCommandEvent,
    ExecutionEvent,
    ScenarioEvent,
    SecondInputPolicy,
)
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile, StorageEnergyEvent
from oilfield_energy.workflows.research_case.contracts_fleet import FleetNetworkObjective
from oilfield_energy.workflows.research_case.contracts_inventory import InventoryRegion

from .contracts_numerical import ProjectCase


@dataclass(frozen=True)
class FleetBus:
    id: str
    name: str
    voltage_kv: float | None


@dataclass(frozen=True)
class FleetBranch:
    start: str
    end: str


@dataclass(frozen=True)
class FleetAsset:
    id: str
    name: str
    node: str
    kind: Literal["wind", "pv", "storage", "svg"]
    capacity: float
    energy_mwh: float | None = None


@dataclass(frozen=True)
class FleetRegion:
    id: str
    nodes: tuple[FleetBus, ...]
    branches: tuple[FleetBranch, ...]
    resources: tuple[FleetAsset, ...]


@dataclass(frozen=True)
class FleetNetworkIdentity:
    bus_ids: tuple[str, ...]
    branch_ids: tuple[str, ...]
    branch_kinds: tuple[str, ...]


@dataclass(frozen=True)
class FleetProfile:
    study: SingleFleetProfile
    region: InventoryRegion | FleetRegion
    revision: str
    pcc_target: tuple[float, float] | None = None
    execution_events: tuple[ExecutionEvent, ...] = ()
    storage_energy_events: tuple[StorageEnergyEvent, ...] | None = None
    device_command_events: tuple[DeviceCommandEvent, ...] = ()

    def energy_events(self) -> tuple[StorageEnergyEvent, ...]:
        return profile_energy_events(self.study, self.region.id, self.storage_energy_events)

    def terminal_event_targets(self) -> dict[str, float]:
        """Expose complete end-only event schedules to the storage proposal solver."""
        events = self.storage_energy_events
        end = self.study.step_minutes * self.study.periods
        if not events or any(event.deadline_minute != end for event in events):
            return {}
        targets = {event.device_id: event.target_mwh for event in events}
        if len(targets) != len(events) or targets.keys() != {d.id for d in self.study.storage}:
            return {}
        return targets

    def billing_inputs(
        self, sampling: SecondInputPolicy, events: tuple[ScenarioEvent, ...] | list[ScenarioEvent]
    ) -> str:
        """Identify the common experiment inputs, independent of operating strategy."""
        inputs = {
            "region": self.region.id,
            "study": self.study.model_dump(mode="json", exclude={"local_rules", "assumptions"}),
            "sampling": sampling.model_dump(mode="json"),
            "events": [e.model_dump(mode="json") for e in events],
            "execution_events": [e.model_dump(mode="json") for e in self.execution_events],
            "energy_events": [e.model_dump(mode="json") for e in self.energy_events()],
            "commands": [e.model_dump(mode="json") for e in self.device_command_events],
        }
        return sha256(
            json.dumps(inputs, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()


@dataclass(frozen=True)
class ClusterFleetProfile:
    profiles: tuple[tuple[str, FleetProfile], ...]
    import_limit_mw: float
    min_power_factor: float
    startup_generation_fraction: float | None
    revision: str
    tie_names: tuple[str, ...] = ()
    backup_mode: Literal["invariant", "finite_study"] = "invariant"
    network_objective: FleetNetworkObjective | None = None

    @property
    def rolling_horizon_intervals(self) -> int | None:
        return fleet_rolling_limit(self.profiles, self.network_objective)


def fleet_rolling_limit(
    profiles: tuple[tuple[str, FleetProfile], ...],
    network_objective: FleetNetworkObjective | None,
) -> int | None:
    declared = [profile.study.rolling_horizon_intervals for _, profile in profiles]
    if network_objective is not None:
        declared.append(network_objective.rolling_horizon_intervals)
    return min(
        (limit for limit in declared if limit is not None),
        default=None,
    )


SimulationInput = ProjectCase | FleetProfile | ClusterFleetProfile
