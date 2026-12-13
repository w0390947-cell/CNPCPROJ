"""Job status and history contracts shared by the coordinator and transports."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from oilfield_energy.workflows.cluster_execution.contracts import RollingProgress


class JobState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class JobStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    simulation_id: str
    name: str
    state: JobState
    created_at: str
    updated_at: str
    stage: str | None = None
    stage_label: str | None = None
    stage_sequence: int | None = None
    total_stages: int = Field(default=6, ge=1)
    rolling: RollingProgress | None = None
    result_available: bool = False
    error_code: str | None = None
    error_message: str | None = None
    result_kind: Literal["hourly_dispatch"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    local_operation_incomplete: Literal[True] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class RunHistoryEntry(BaseModel):
    simulation_id: str
    name: str
    created_at: str
    state: JobState
    research: bool
    result_kind: Literal["hourly_dispatch"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    local_operation_incomplete: Literal[True] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
