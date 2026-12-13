# pyright: strict
"""Whole-run paper metrics with explicit missing-cost and comparison status."""

from typing import Literal

from pydantic import (
    Field,
    GetJsonSchemaHandler,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

from .contracts_assessment import PairedCostSubset, PaperAssessment
from .contracts_comparison import ComparisonIdentity, PairedComparisonSource
from .contracts_experiment import ExperimentValue
from .contracts_service_metrics import (
    SERVICE_THRESHOLDS,
    PairedServiceThreshold,
    ServiceAssessment,
)


class TimingDistribution(ExperimentValue):
    count: int = Field(ge=0)
    p50_seconds: float | None = None
    p95_seconds: float | None = None
    p99_seconds: float | None = None
    maximum_seconds: float | None = None


def _metric_field_schema(schema: CoreSchema) -> CoreSchema:
    fields = schema.copy()
    if fields["type"] == "function-after":
        fields["schema"] = _metric_field_schema(fields["schema"])
    elif fields["type"] == "model":
        fields.pop("serialization", None)
    return fields


class MetricValue(ExperimentValue):
    """Wrap serializers below only omit optional legacy provenance fields."""

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        # Describe the actual model fields, not the wrapper's generic dict
        # return annotation. All emitted v1/v2 objects obey this field schema.
        return handler(_metric_field_schema(core_schema))


class PaperRunMetrics(MetricValue):
    version: Literal[
        "paper-run-metrics-v1",
        "paper-run-metrics-v2",
        "paper-run-metrics-v3",
        "paper-run-metrics-v4",
    ] = "paper-run-metrics-v1"
    comparison: ComparisonIdentity | None = None
    assessment: PaperAssessment | None = None
    service_assessment: ServiceAssessment | None = None
    run_id: str
    seed: int
    method: str
    input_sha256: str
    complete_minutes: int
    service_and_safety_success: bool = Field(
        description="Historical strict control certification and return composite; not the paper 1% tracking verdict. See service_assessment."
    )
    observed_no_violations: bool
    physical_failed_minutes: int = Field(ge=0)
    physical_unknown_minutes: int = Field(ge=0)
    initial_guarantee_established: bool
    known_cost_subtotal_cny: float
    missing_purchase_minutes: int
    complete_bill_cny: float | None
    inventory_value_cny_per_stored_mwh: float
    inventory_credit_cny: float
    inventory_adjusted_bill_cny: float | None
    backup_minutes: int
    emergency_minutes: int
    joint_recovery_attempts: int
    candidate_rejections: int
    deadline_unknown: int
    deadline_failed: int
    external_offers: int
    rejected_offers: int
    service_rmse_mw_by_region: tuple[float | None, ...]
    service_max_error_mw_by_region: tuple[float | None, ...]
    service_cluster_rmse_mw: float | None
    missing_delivery_observations: int
    decision_times: TimingDistribution
    publication_ready: Literal[False] = False

    @model_validator(mode="after")
    def comparison_version(self) -> "PaperRunMetrics":
        if self.version == "paper-run-metrics-v4":
            if (
                self.assessment is None
                or self.assessment.input_sha256 != self.input_sha256
                or self.assessment.observation_minutes != self.complete_minutes
            ):
                raise ValueError("v4 requires matching full observation assessment")
            if (
                self.service_assessment is not None
                and self.service_assessment.input_sha256 != self.input_sha256
            ):
                raise ValueError("service assessment input identity differs")
            return self
        if self.assessment is not None:
            raise ValueError("observation assessment requires metrics v4")
        if self.version == "paper-run-metrics-v3":
            if self.service_assessment is None or not self.service_assessment.events:
                raise ValueError("v3 metrics require E5 service assessment")
            if self.service_assessment.input_sha256 != self.input_sha256:
                raise ValueError("service assessment input identity differs")
        elif self.service_assessment is not None:
            raise ValueError("historical metrics cannot carry new service assessment")
        if self.version != "paper-run-metrics-v3" and (
            self.version == "paper-run-metrics-v2"
        ) != (self.comparison is not None):
            raise ValueError(
                "v2 metrics require comparison provenance; v1 must not carry it"
            )
        return self

    @model_serializer(mode="wrap")
    def preserve_v1_shape(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if self.version == "paper-run-metrics-v1":
            data.pop("comparison", None)
        if self.version not in ("paper-run-metrics-v3", "paper-run-metrics-v4"):
            data.pop("service_assessment", None)
        if self.version != "paper-run-metrics-v4":
            data.pop("assessment", None)
        return data


class PairedPaperMetrics(MetricValue):
    version: Literal[
        "paper-paired-metrics-v1",
        "paper-paired-metrics-v2",
        "paper-paired-metrics-v3",
        "paper-paired-metrics-v4",
    ] = "paper-paired-metrics-v1"
    comparison_sources: tuple[PairedComparisonSource, ...] = ()
    service_thresholds: tuple[PairedServiceThreshold, ...] = ()
    success_costs: tuple[PairedCostSubset, ...] = ()
    left: str
    right: str
    paired_runs: int
    both_successful: int = Field(
        description="Both satisfy historical strict composite; E5 relative success is reported separately in service_thresholds."
    )
    left_unsuccessful: int
    right_unsuccessful: int
    both_complete_costs: int
    missing_cost_pairs: int
    cost_difference_mean_cny: float | None
    cost_difference_ci95_cny: tuple[float, float] | None
    bootstrap_draws: int
    bootstrap_seed: int
    cost_scope: Literal["all_pairs_with_both_complete_costs_including_failures"] = (
        "all_pairs_with_both_complete_costs_including_failures"
    )
    publication_ready: Literal[False] = False

    @model_validator(mode="after")
    def comparison_version(self) -> "PairedPaperMetrics":
        if self.version == "paper-paired-metrics-v4":
            if len(self.comparison_sources) != self.paired_runs or tuple(
                s.criterion for s in self.success_costs
            ) != (
                "task_physical_success",
                "e5_relative_1pct_return_success",
                "strict_control_success",
            ):
                raise ValueError("v4 requires paired provenance and success subsets")
            if (
                self.service_thresholds
                and tuple(t.threshold for t in self.service_thresholds)
                != SERVICE_THRESHOLDS
            ):
                raise ValueError("v4 service pairing requires all four thresholds")
            return self
        if self.success_costs:
            raise ValueError("success subsets require v4")
        if self.version in ("paper-paired-metrics-v2", "paper-paired-metrics-v3"):
            if len(self.comparison_sources) != self.paired_runs:
                raise ValueError("v2 paired metrics require every paired source")
        elif self.comparison_sources:
            raise ValueError("v1 paired metrics must not carry v2 provenance")
        if self.version == "paper-paired-metrics-v3":
            if (
                tuple(t.threshold for t in self.service_thresholds)
                != SERVICE_THRESHOLDS
            ):
                raise ValueError("v3 paired metrics require the four E5 thresholds")
        elif self.service_thresholds:
            raise ValueError(
                "historical paired metrics cannot carry service assessment"
            )
        return self

    @model_serializer(mode="wrap")
    def preserve_v1_shape(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if self.version == "paper-paired-metrics-v1":
            data.pop("comparison_sources", None)
        if self.version not in ("paper-paired-metrics-v3", "paper-paired-metrics-v4"):
            data.pop("service_thresholds", None)
        if self.version != "paper-paired-metrics-v4":
            data.pop("success_costs", None)
        return data
