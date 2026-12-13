# pyright: strict
"""Explicit L1 adaptation, aggregate PCC request and per-device return target."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.modules.dispatch.contracts import DLRPacket
from oilfield_energy.workflows.baseline_study.contracts import Commands, PhysicalStep


class Value(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class DLRACRequest(Value):
    version: Literal["dlr-ac-aggregate-v2"] = "dlr-ac-aggregate-v2"
    discharge_requests_mw: tuple[float, ...]
    reserved_mwh: float = Field(gt=0)
    recovery_minutes: int = Field(ge=1)
    tracking_tolerance_mw: float = Field(default=1e-3, gt=0)
    return_tolerance_mwh: float = Field(default=1e-7, gt=0)
    stopped_tolerance_mw: float = Field(default=1e-6, gt=0)
    packet_tolerance_mwh: float = Field(default=1e-10, gt=0)
    fixed_channel_tolerance_mw_mvar: float = Field(default=1e-10, gt=0)
    scales: tuple[float, ...] = (1.0, 1.05, 0.75, 0.5, 0.0)
    transfers: tuple[float, ...] = (-1.0, -0.5, -0.25, 0.25, 0.5, 1.0)
    svg_shifts_mvar: tuple[float, ...] = (0.0, -0.1, 0.1)
    loss_correction_iterations: int = Field(default=3, ge=0, le=20)
    max_candidates: int = Field(default=1024, ge=1)
    projection_budget_seconds: float = Field(default=45, gt=0)

    @model_validator(mode="after")
    def scope(self) -> "DLRACRequest":
        if not self.discharge_requests_mw or any(
            x < 0 for x in self.discharge_requests_mw
        ):
            raise ValueError(
                "one nonnegative discharge call followed by recovery required"
            )
        if sum(self.discharge_requests_mw) / 60 > self.reserved_mwh + 1e-10:
            raise ValueError("requested energy exceeds the declared packet")
        if not self.scales or any(x < 0 for x in self.scales) or 0 not in self.scales:
            raise ValueError("nonnegative scales including zero required")
        if any(abs(x) > 1 for x in self.transfers) or not self.svg_shifts_mvar:
            raise ValueError(
                "transfer fractions must lie in [-1,1]; SVG family required"
            )
        return self


class ProjectionAttempt(Value):
    command: Commands
    loss_correction_iteration: int = Field(default=0, ge=0)
    certified: bool
    reason: str = ""
    predicted_delivery_mw: float | None = None
    score: tuple[float, float] | None = None


class DLRACStep(Value):
    stage: Literal["discharge", "recovery"]
    requested_mw: float | None
    reference_storage_mw: tuple[float, ...]
    virtual_remaining_mwh: tuple[float, ...]
    reference_reason: str = ""
    selected_index: int | None
    command: Commands
    attempts: tuple[ProjectionAttempt, ...]
    exhausted: bool
    elapsed_seconds: float = Field(ge=0)
    physical: PhysicalStep
    baseline_pcc_mw: float | None
    delivered_mw: tuple[float | None, ...]
    endpoint_tracking_error_mw: float | None
    maximum_sampled_tracking_error_mw: float | None
    storage_reference_correction_mw: tuple[float, ...]
    pcc_delivery_minus_storage_mw: float | None
    delivered_energy_mwh: float | None
    initial_energy_error_mwh: tuple[float, ...]
    returned: bool


class DLRACResult(Value):
    method: Literal["DLR-AC-adapted-v2"] = "DLR-AC-adapted-v2"
    request: DLRACRequest
    input_sha256: str
    packet: DLRPacket
    baseline_commands: Commands
    target_energy_mwh: tuple[float, ...]
    steps: tuple[DLRACStep, ...]
    complete_endpoint_tracking: bool
    complete_sampled_tracking: bool
    returned_at_end: bool
    first_return_minute: int | None
    physical_certified: bool
    original_dlr_guarantee: Literal[False] = False
    publication_ready: Literal[False] = False
