"""Scheduled storage requirements on the completed-minute clock."""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StorageEnergyEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    event_id: str = Field(min_length=1, max_length=48)
    event_type: Literal["storage_energy_target"]
    target: str = Field(min_length=1)
    device_id: str = Field(min_length=1)
    deadline_minute: int = Field(ge=1, le=1440)
    target_mwh: float = Field(ge=0)
    tolerance_mwh: float = Field(ge=0)

    def assess(self, completed_energy: Sequence[dict[str, float]]) -> tuple[float | None, Literal["pending", "met", "missed"]]:
        actual = (completed_energy[self.deadline_minute - 1].get(self.device_id)
                  if self.deadline_minute <= len(completed_energy) else None)
        if actual is None:
            return None, "pending"
        met = abs(actual - self.target_mwh) <= self.tolerance_mwh + 1e-12
        return actual, "met" if met else "missed"
