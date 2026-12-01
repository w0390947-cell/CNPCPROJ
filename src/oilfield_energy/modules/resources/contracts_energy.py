"""Explicit parameters consumed by signed storage energy integration."""

from dataclasses import dataclass
from typing import Protocol


class EnergyModel(Protocol):
    @property
    def step_minutes(self) -> float: ...

    @property
    def eta_charge(self) -> float: ...

    @property
    def eta_discharge(self) -> float: ...


@dataclass(frozen=True)
class StorageEnergyParameters:
    step_minutes: float
    eta_charge: float
    eta_discharge: float
