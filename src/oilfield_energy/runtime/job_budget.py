"""Admission limits and monotonic deadlines; no numerical or safety semantics."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class JobQueueCapacityError(RuntimeError):
    """No slot is available; reject before allocating another job directory."""


class JobExecutionLimits(BaseModel):
    """Total elapsed seconds include queueing, imports and result preparation.

    The limit is an operator-selected offline resource budget, not a physical
    simulation duration or a per-solver tolerance. Shutdown has its own finite
    budget. Defaults are explicit conservative configuration, not a benchmark.
    """

    model_config = ConfigDict(
        extra="forbid", frozen=True, revalidate_instances="always"
    )
    total_seconds: float = Field(
        default=3600.0, gt=0, le=604800, allow_inf_nan=False, strict=True
    )
    max_queued_jobs: int = Field(default=8, ge=1, strict=True)
    watchdog_interval_seconds: float = Field(
        default=0.05, gt=0, le=1, allow_inf_nan=False, strict=True
    )


class JobExecutionRecord(BaseModel):
    """Immutable execution_policy.json v1; wall time is for audit, not timing."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal["job-execution-policy-v1"] = "job-execution-policy-v1"
    job_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    limits: JobExecutionLimits
    admitted_at: datetime
    deadline_at: datetime

    @model_validator(mode="after")
    def validate_times(self) -> "JobExecutionRecord":
        if self.admitted_at.utcoffset() is None or self.deadline_at.utcoffset() is None:
            raise ValueError("execution timestamps must include a timezone")
        duration = (self.deadline_at - self.admitted_at).total_seconds()
        if abs(duration - self.limits.total_seconds) > 0.000001:
            raise ValueError(
                "recorded deadline disagrees with the admitted total budget"
            )
        return self
