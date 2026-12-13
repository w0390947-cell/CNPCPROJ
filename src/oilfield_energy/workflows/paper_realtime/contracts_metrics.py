# pyright: strict
"""Computation evidence, distinct from physical trajectory decision durations."""

from typing import Literal

from pydantic import (
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from oilfield_energy.workflows.baseline_study.contracts import (
    MetricValue,
    PairedCostSubset,
    PaperRunMetrics,
)

from .contracts_execution import AsyncSettings, Value


class WorkerMeasurement(Value):
    # Projection of the versioned worker artifact; the full file stays archived.
    model_config = ConfigDict(frozen=True, extra="ignore", allow_inf_nan=False)
    process_id: int
    cpu_seconds: float = Field(ge=0)
    peak_resident_bytes: int | None = Field(default=None, ge=0)
    numerical_reuse_exercised: bool = False
    setup_seconds: float | None = None
    candidate_seconds: float | None = None
    selection_seconds: float | None = None
    control_and_evidence_seconds: float | None = None
    serialization_seconds: float | None = None
    candidate_stages_seconds: dict[str, float] = Field(default_factory=dict)
    workspace_builds: int = 0
    workspace_reuses: int = 0
    cross_job_workspace_reuses: int = 0


class WorkerObservation(Value):
    job_id: int
    status: str | None = None
    last_worker_progress: dict[str, str | int] | None = None
    resource_usage: WorkerMeasurement | None


class ComputationResources(Value):
    model_config = ConfigDict(frozen=True, extra="ignore", allow_inf_nan=False)
    resident_initialization_seconds: float = Field(default=0, ge=0)
    workers: tuple[WorkerObservation, ...]


class ComputationTiming(Value):
    mean: float | None
    count: int
    p50: float | None
    p95: float | None
    p99: float | None
    maximum: float | None


class ComputationMetrics(Value):
    version: Literal["paper-computation-metrics-v1"] = "paper-computation-metrics-v1"
    variant: str
    common_input_sha256: str
    input_sha256: str
    result_sha256: str
    resources_sha256: str
    settings: AsyncSettings
    default_budget_seconds: float
    physical: PaperRunMetrics
    end_to_end: ComputationTiming
    completed_end_to_end: ComputationTiming
    latency_scope: Literal["observed_termination_excluding_end_cancellation"] = (
        "observed_termination_excluding_end_cancellation"
    )
    jobs: int
    completed: int
    timeout: int
    worker_failed: int
    cancelled: int
    injected_timeouts: int
    candidate_outage_jobs: int
    adverse_candidate_jobs: int
    adverse_candidate_exercised_jobs: int
    admitted: int
    rejected_completed: int
    timeout_rate: float | None
    initialization_seconds: float
    resident_initialization_seconds: float
    timing_valid: bool
    missing_worker_measurements: int
    known_worker_cpu_seconds: float
    maximum_observed_process_peak_bytes: int | None
    numerical_reuse_jobs: int
    first_emergency_minute: int | None
    maximum_backup_streak_minutes: int
    continuation_minutes: int
    bound_scope: Literal[
        "saved_finite_library_bounds_only; unknown_bounds_remain_null"
    ] = "saved_finite_library_bounds_only; unknown_bounds_remain_null"
    publication_ready: Literal[False] = False


class ComputationPair(MetricValue):
    version: Literal["paper-computation-pair-v1", "paper-computation-pair-v2"] = (
        "paper-computation-pair-v1"
    )
    success_costs: tuple[PairedCostSubset, ...] = ()
    left: str
    right: str
    independent_runs: int
    sources: tuple[tuple[str, str], ...]
    timeout_rate_difference: tuple[float, float, float] | None
    mean_latency_difference: tuple[float, float, float] | None
    complete_cost_difference: tuple[float, float, float] | None
    missing_cost_pairs: int
    resampling_unit: Literal["paired_complete_run"] = "paired_complete_run"
    draws: int
    seed: int

    @model_validator(mode="after")
    def evidence_version(self) -> "ComputationPair":
        if (self.version == "paper-computation-pair-v2") != bool(self.success_costs):
            raise ValueError("success subsets require computation pair v2")
        return self

    @model_serializer(mode="wrap")
    def legacy(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if self.version == "paper-computation-pair-v1":
            data.pop("success_costs", None)
        return data
