# pyright: strict
"""Independent numerical objects; these records never grant execution safety."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .contracts_device import TubeState


class ValidationObjectSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    model: Literal["independent-linear-v1", "continuous-zoh-rk4-v1"] = (
        "independent-linear-v1"
    )
    integration_seconds: float = Field(default=1, gt=0, le=1)
    time_constant_multiplier: float = Field(default=1, gt=0)
    command_delay_seconds: float = Field(default=0, ge=0, lt=60)
    eta_charge: float | None = Field(default=None, gt=0, le=1)
    eta_discharge: float | None = Field(default=None, gt=0, le=1)


class ValidationTrajectory(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    settings: ValidationObjectSettings
    seconds: tuple[float, ...]
    states: tuple[TubeState, ...]
    safety_certified: Literal[False] = False
