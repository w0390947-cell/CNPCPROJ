"""Settings and observations of the local anti-export controller."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LocalOperatingRules(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    version: Literal["local-pv-v1"] = "local-pv-v1"
    emergency_change_fraction: float = Field(default=0.10, gt=0)
    recovery_step_fraction: float = Field(default=0.25, gt=0, le=1)
    recovery_wait_minutes: int = Field(default=3, ge=1)
    # Positive is discharge. A daily table starts at 00:00 Beijing time.
    storage_schedule_clock: Literal["study", "daily_utc_plus_8"] = Field(
        default="study", exclude_if=lambda clock: clock == "study"
    )
    storage_schedule_mw: dict[str, tuple[float, ...]] = Field(default_factory=dict)


class LocalPvDecision(BaseModel, frozen=True):
    before_import_mw: float
    risk_mw: float
    safety_mw: float
    restore_mw: float
    cap_mw: float
    action: Literal["follow", "hold", "debounce", "curtail", "emergency", "restore"]
