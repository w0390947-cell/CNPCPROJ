"""Absolute hard tasks and evidence for their retained executable continuation."""

from typing import Literal

from pydantic import Field, model_validator

from oilfield_energy.modules.control.contracts import (
    EnergyReturnPolicy,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceState,
    TubeBox,
    TubeState,
)

from .contracts_domain import SingleValue


class TerminalEnergyTask(SingleValue, frozen=True):
    task_id: str = Field(min_length=1)
    deadline_step: int = Field(gt=0)
    energy_mwh: PowerInterval
    source: str = Field(min_length=1)
    resource_id: str | None = Field(default=None, min_length=1, exclude_if=lambda value: value is None)

    def interval(self, box: DeviceBox) -> PowerInterval:
        if isinstance(box, TubeBox):
            return box.energy_mwh
        if self.resource_id is None or self.resource_id not in box.storage_energy_mwh:
            raise ValueError("energy task has no matching PCS interval")
        return box.storage_energy_mwh[self.resource_id]

    def measured_energy(self, state: DeviceState) -> float:
        if isinstance(state, TubeState):
            return state.energy_mwh
        if self.resource_id is None or self.resource_id not in state.storage_energy_mwh:
            raise ValueError("energy task has no matching PCS state")
        return state.storage_energy_mwh[self.resource_id]


class TaskContinuation(SingleValue, frozen=True):
    task: TerminalEnergyTask
    recovery_start_step: int = Field(ge=0)
    policies: tuple[EnergyReturnPolicy, ...] = ()
    tubes: tuple[DeviceBox, ...]
    deadline_energy_mwh: PowerInterval
    additional_deadline_energy_mwh: dict[str, PowerInterval] = Field(default_factory=dict, exclude_if=lambda v: not v)

    def covers(self, tasks: tuple[TerminalEnergyTask, ...]) -> bool:
        bounds = self.additional_deadline_energy_mwh
        return bounds.keys() == {t.resource_id for t in tasks} and all(
            t.resource_id is not None and t.energy_mwh.low <= bounds[t.resource_id].low
            and bounds[t.resource_id].high <= t.energy_mwh.high for t in tasks
        )

    @model_validator(mode="after")
    def coverage(self) -> "TaskContinuation":
        if len(self.tubes) != len(self.policies) + 1 or not (
            self.task.energy_mwh.low
            <= self.deadline_energy_mwh.low
            <= self.deadline_energy_mwh.high
            <= self.task.energy_mwh.high
        ):
            raise ValueError("hard task continuation has no matching energy evidence")
        return self


class HardTaskAssessment(SingleValue, frozen=True):
    guarantee: Literal["not_required", "unproven", "maintained", "assumption_violated"]
    outcome: Literal["not_required", "pending", "met", "missed"]
    initial_certified: bool = False
    reason: str = ""
