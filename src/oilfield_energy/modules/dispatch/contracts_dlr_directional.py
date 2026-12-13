"""Physical energy coordinates for separate discharge-first and charge-first cycles."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Direction = Literal["discharge", "charge"]


class DLRStorage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    device_id: str
    initial_mwh: float
    minimum_mwh: float
    maximum_mwh: float
    discharge_mw: float = Field(gt=0)
    charge_mw: float = Field(gt=0)
    eta_charge: float = Field(gt=0, le=1)
    eta_discharge: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def energy(self) -> "DLRStorage":
        if (
            not self.minimum_mwh <= self.initial_mwh <= self.maximum_mwh
            or self.minimum_mwh >= self.maximum_mwh
        ):
            raise ValueError("invalid physical initial energy")
        return self


class DirectionalPacket(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    direction: Direction
    devices: tuple[DLRStorage, ...]
    reserved_mwh: float
    virtual_input_energy_mwh: tuple[float, ...]
    recovery_external_energy_mwh: tuple[float, ...]
    minimum_recovery_hours: float
    scope: Literal["directional_integrator; no_AC_or_response_guarantee"] = (
        "directional_integrator; no_AC_or_response_guarantee"
    )


class DirectionalCycleRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["dlr-directional-cycle-v1"] = "dlr-directional-cycle-v1"
    direction: Direction
    devices: tuple[DLRStorage, ...]
    reserved_mwh: float = Field(gt=0)
    request_magnitudes_mw: tuple[float, ...]
    step_hours: float = Field(gt=0)

    @model_validator(mode="after")
    def full_packet(self) -> "DirectionalCycleRequest":
        if (
            not self.request_magnitudes_mw
            or any(x < 0 for x in self.request_magnitudes_mw)
            or abs(
                sum(self.request_magnitudes_mw) * self.step_hours - self.reserved_mwh
            )
            > 1e-9
        ):
            raise ValueError(
                "nonnegative magnitudes must consume the complete declared packet"
            )
        return self


class DirectionalCycleResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["dlr-directional-cycle-result-v1"] = (
        "dlr-directional-cycle-result-v1"
    )
    packet: DirectionalPacket
    call_power_mw: tuple[tuple[float, ...], ...]
    physical_energy_mwh: tuple[tuple[float, ...], ...]
    recovery_power_mw: tuple[float, ...]
    complete_tracking: bool
    returned: bool
    failure_reason: str
