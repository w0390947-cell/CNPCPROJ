# pyright: strict
"""DLR's extractable-energy coordinates (MWh, MW, hours), without AC claims."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DLRDevice(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    device_id: str = Field(min_length=1)
    discharge_mw: float = Field(gt=0)
    charge_mw: float = Field(gt=0)
    extractable_mwh: float = Field(ge=0)
    round_trip_efficiency: float = Field(gt=0, le=1)


class DLRPacket(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    model: Literal["evans-dlr-integrator-v1"] = "evans-dlr-integrator-v1"
    devices: tuple[DLRDevice, ...]
    reserved_mwh: float = Field(ge=0)
    truncation_hours: float = Field(ge=0)
    virtual_energy_mwh: tuple[float, ...]
    recharge_energy_mwh: float = Field(ge=0)
    minimum_recharge_hours: float = Field(ge=0)
    recharge_power_mw: float = Field(ge=0)

    @model_validator(mode="after")
    def axes(self) -> "DLRPacket":
        if not self.devices or len({x.device_id for x in self.devices}) != len(
            self.devices
        ):
            raise ValueError("DLR requires distinct device identities")
        if len(self.virtual_energy_mwh) != len(self.devices):
            raise ValueError("virtual energy axis differs")
        return self


class DLRCycleRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["dlr-full-packet-cycle-v1"] = "dlr-full-packet-cycle-v1"
    devices: tuple[DLRDevice, ...]
    reserved_mwh: float = Field(gt=0)
    discharge_requests_mw: tuple[float, ...]
    discharge_step_hours: float = Field(gt=0)
    recharge_step_hours: float = Field(default=1 / 60, gt=0)

    @model_validator(mode="after")
    def full_packet(self) -> "DLRCycleRequest":
        if not self.discharge_requests_mw or any(
            p < 0 for p in self.discharge_requests_mw
        ):
            raise ValueError("nonnegative discharge trace required")
        if (
            abs(
                sum(self.discharge_requests_mw) * self.discharge_step_hours
                - self.reserved_mwh
            )
            > 1e-9
        ):
            raise ValueError(
                "this original-problem check requires use of the full reserved packet"
            )
        return self


class DLRCycleStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    stage: Literal["discharge", "recharge"]
    start_hours: float = Field(ge=0)
    duration_hours: float = Field(gt=0)
    requested_mw: float
    delivered_mw: tuple[float, ...]
    remaining_extractable_mwh: tuple[float, ...]
    accepted: bool
    reason: str = ""


class DLRCycleResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    model: Literal["evans-dlr-integrator-v1"] = "evans-dlr-integrator-v1"
    packet: DLRPacket
    steps: tuple[DLRCycleStep, ...]
    complete_discharge: bool
    returned: bool
    maximum_power_error_mw: float = Field(ge=0)
    maximum_return_energy_error_mwh: float | None = None
    recharge_hours: float | None = None
    network_certified: Literal[False] = False
