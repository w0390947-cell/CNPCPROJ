"""Scheduled P/Q requests and minute-level receipts for offline studies."""

from typing import Literal, Self

from pydantic import Field, model_validator

from oilfield_energy.modules.resources.contracts import TubeValue

from .contracts_external import ExecutionTarget


class DeviceCommandEvent(TubeValue, frozen=True):
    event_type: Literal["device_pq_command"]
    event_id: str = Field(min_length=1, max_length=48)
    target: ExecutionTarget
    device_id: ExecutionTarget
    start_minute: int = Field(ge=0, lt=1440)
    validity_minutes: int = Field(gt=0, le=1440)
    p_mw: float
    q_mvar: float

    @property
    def end_minute(self) -> int:
        return self.start_minute + self.validity_minutes

    @model_validator(mode="after")
    def clock(self) -> Self:
        if self.end_minute > 1440:
            raise ValueError("设备指令的有效期超出算例时间范围")
        return self


class DeviceCommandReceipt(TubeValue, frozen=True):
    request: DeviceCommandEvent
    accepted: bool
    status: Literal["executing", "reached", "rejected", "expired", "unconfirmed", "released_early"]
    reason: str
    applied_p_mw: float | None = None
    applied_q_mvar: float | None = None
    actual_p_mw: float | None = None
    actual_q_mvar: float | None = None
