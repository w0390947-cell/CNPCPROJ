# pyright: strict
"""Independent paper E5 assessment; never a control authorization."""

from typing import Literal

from pydantic import Field, model_validator

from .contracts_experiment import ExperimentValue

SERVICE_THRESHOLDS = (0.005, 0.01, 0.02, 0.05)
DeliveryVerdict = Literal["passed", "failed", "unknown", "not_applicable"]


class ErrorRange(ExperimentValue):
    low: float
    high: float

    @model_validator(mode="after")
    def ordered(self) -> "ErrorRange":
        if self.low > self.high:
            raise ValueError("reversed error bounds")
        return self


class ServiceErrorSummary(ExperimentValue):
    amplitude_mw: float = Field(ge=0)
    expected_nodes: int = Field(ge=0)
    observed_nodes: int = Field(ge=0)
    missing_nodes: int = Field(ge=0)
    # Bounds over observed nodes only; missing nodes never become zero errors.
    max_absolute_mw: ErrorRange | None
    rmse_mw: ErrorRange | None
    max_absolute_relative: ErrorRange | None
    rmse_relative: ErrorRange | None


class ServiceEndpointError(ExperimentValue):
    request_minute: int
    response_minute: int
    requested_mw: tuple[float, ...]
    regional_error_mw: tuple[ErrorRange | None, ...]
    cluster_error_mw: ErrorRange | None
    regional_absolute_relative: tuple[ErrorRange | None, ...]
    cluster_absolute_relative: ErrorRange | None


class ServiceEventThreshold(ExperimentValue):
    threshold: float
    regions: tuple[DeliveryVerdict, ...]
    cluster: DeliveryVerdict
    tracking: DeliveryVerdict
    safe_delivery: DeliveryVerdict
    delivery_and_return: DeliveryVerdict


class ServiceEventAssessment(ExperimentValue):
    call_id: str
    start_minute: int
    end_minute: int
    admission: Literal["accepted", "rejected", "unknown"]
    strict_complete_delivery: bool | None
    physical_certification: DeliveryVerdict
    observed_physical_violation: bool
    withdrawn: bool
    returned_minute: int | None
    return_status: Literal["returned", "not_observed", "not_applicable"]
    observation_end_minute: int
    return_window_complete: bool
    regional_errors: tuple[ServiceErrorSummary, ...]
    cluster_errors: ServiceErrorSummary
    endpoints: tuple[ServiceEndpointError, ...]
    thresholds: tuple[ServiceEventThreshold, ...]


class ServiceThresholdSummary(ExperimentValue):
    threshold: float
    external_offers: int
    accepted: int
    rejected: int
    admission_unknown: int
    tracking_passed: int
    tracking_failed: int
    tracking_unknown: int
    tracking_not_applicable: int
    safe_delivery_passed: int
    safe_delivery_failed: int
    safe_delivery_unknown: int
    delivery_and_return_passed: int
    acceptance_rate: float | None
    accepted_tracking_success_rate: float | None
    external_tracking_success_rate: float | None
    accepted_safe_delivery_success_rate: float | None
    external_safe_delivery_success_rate: float | None


class ServiceAssessment(ExperimentValue):
    version: Literal["e5-relative-endpoint-v1"] = "e5-relative-endpoint-v1"
    input_sha256: str
    result_sha256: str
    primary_threshold: float = 0.01
    normalization: Literal["declared_regional_R_and_sum_R"] = (
        "declared_regional_R_and_sum_R"
    )
    timing: Literal["request_k_against_endpoint_k_plus_1"] = (
        "request_k_against_endpoint_k_plus_1"
    )
    error_scope: Literal["recorded_interval_bounds_observed_nodes_only"] = (
        "recorded_interval_bounds_observed_nodes_only"
    )
    regions: tuple[str, ...]
    events: tuple[ServiceEventAssessment, ...]
    thresholds: tuple[ServiceThresholdSummary, ...]
    publication_ready: Literal[False] = False

    @model_validator(mode="after")
    def frozen_policy(self) -> "ServiceAssessment":
        if (
            self.primary_threshold != 0.01
            or tuple(t.threshold for t in self.thresholds) != SERVICE_THRESHOLDS
        ):
            raise ValueError(
                "paper E5 policy requires primary 1% and all four frozen thresholds"
            )
        if any(
            tuple(t.threshold for t in e.thresholds) != SERVICE_THRESHOLDS
            for e in self.events
        ):
            raise ValueError("event threshold matrix differs")
        return self


class PairedServiceThreshold(ExperimentValue):
    threshold: float
    left: ServiceThresholdSummary
    right: ServiceThresholdSummary
    independent_runs: int
    # Mean of run-level external-offer success fractions, not pooled events.
    tracking_rate_difference_mean: float
    tracking_rate_difference_ci95: tuple[float, float]
    safe_delivery_rate_difference_mean: float
    safe_delivery_rate_difference_ci95: tuple[float, float]
    resampling_unit: Literal["paired_complete_run"] = "paired_complete_run"
