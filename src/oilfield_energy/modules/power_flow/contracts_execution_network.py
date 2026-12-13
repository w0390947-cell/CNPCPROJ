"""Observed execution checks, separate from interval certificates and job status."""

from typing import Literal

from pydantic import Field, model_validator

from .contracts_envelope import EnvelopeValue

ExecutionCheckKind = Literal[
    "reverse_flow",
    "import_below_minimum",
    "import_above_maximum",
    "voltage",
    "branch_capacity",
    "power_factor",
]
EXECUTION_CHECKS: tuple[ExecutionCheckKind, ...] = (
    "reverse_flow",
    "import_below_minimum",
    "import_above_maximum",
    "voltage",
    "branch_capacity",
    "power_factor",
)


class ExecutionNetworkFinding(EnvelopeValue, frozen=True):
    minute: int = Field(ge=0)
    sample_second: float | None = Field(default=None, ge=0, le=60)
    component: str | None = None
    value: float | None = None
    limit: float | None = None
    reason: str | None = None


class ExecutionNetworkCheck(EnvelopeValue, frozen=True):
    kind: ExecutionCheckKind
    assessed_minutes: int = Field(ge=0)
    violation_minutes: int = Field(ge=0)
    first: ExecutionNetworkFinding | None = None

    @model_validator(mode="after")
    def evidence(self):
        if bool(self.violation_minutes) != (self.first is not None):
            raise ValueError(
                "execution network violation count requires first evidence"
            )
        return self


class ExecutionNetworkStop(EnvelopeValue, frozen=True):
    stage: Literal["startup", "reference", "execution", "unknown"]
    at: ExecutionNetworkFinding


class ExecutionNetworkAssessment(EnvelopeValue, frozen=True):
    version: Literal["single-execution-network-v1"] = "single-execution-network-v1"
    basis: Literal["sampled_ac_points", "archived_summary"]
    requested_minutes: int = Field(gt=0)
    completed_minutes: int = Field(ge=0)
    sample_seconds: int = Field(gt=0)
    checks: tuple[ExecutionNetworkCheck, ...]
    missing_point_minutes: int | None = Field(default=None, ge=0)
    first_missing_point: ExecutionNetworkFinding | None = None
    unproven_minutes: int | None = Field(default=None, ge=0)
    first_unproven: ExecutionNetworkFinding | None = None
    stop: ExecutionNetworkStop | None = None

    @model_validator(mode="after")
    def coverage(self):
        if tuple(row.kind for row in self.checks) != EXECUTION_CHECKS:
            raise ValueError(
                "execution network assessment requires the standard check axis"
            )
        if self.completed_minutes > self.requested_minutes or any(
            max(row.assessed_minutes, row.violation_minutes) > self.requested_minutes
            for row in self.checks
        ):
            raise ValueError("execution network assessment exceeds the requested clock")
        return self
