# pyright: strict
"""Versioned post-run evidence. Node certificates never authorize control."""

from typing import Literal

from pydantic import Field, model_validator

from .contracts_experiment import ExperimentValue

AssessmentVerdict = Literal["passed", "failed", "unknown", "not_applicable"]


class ReadinessNode(ExperimentValue):
    minute: int = Field(ge=0)
    energy: tuple[AssessmentVerdict, ...]
    power: tuple[AssessmentVerdict, ...]
    full: AssessmentVerdict
    full_witness_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    full_reason: str
    evaluation_seconds: float = Field(ge=0)
    occupied: bool
    accepting_new_request: AssessmentVerdict

    @model_validator(mode="after")
    def evidence(self) -> "ReadinessNode":
        if (self.full == "passed") != (self.full_witness_sha256 is not None):
            raise ValueError("positive full reserve requires a reproducible witness digest")
        if self.occupied and self.accepting_new_request != "failed":
            raise ValueError("occupied service cannot accept another identical product")
        if self.accepting_new_request == "passed" and self.full != "passed":
            raise ValueError("new admission requires full reserve certification")
        return self


class RecoveryMilestone(ExperimentValue):
    task_id: str
    region: str
    direction: str
    required_mw: float
    released_minute: int
    deadline_minute: int
    observation_end_minute: int
    first_energy_minute: int | None
    first_power_minute: int | None
    first_full_minute: int | None
    energy_unknown_nodes: int
    power_unknown_nodes: int
    full_unknown_nodes: int
    deadline: AssessmentVerdict
    scope: Literal["first_observed_since_release; null_is_right_censored_or_unknown"] = (
        "first_observed_since_release; null_is_right_censored_or_unknown"
    )


class AvailabilitySummary(ExperimentValue):
    observed_minutes: int = Field(ge=0)
    certified_minutes: int = Field(ge=0)
    unknown_minutes: int = Field(ge=0)
    failed_minutes: int = Field(ge=0)
    occupied_minutes: int = Field(ge=0)
    accepting_minutes: int = Field(ge=0)
    certified_fraction: float | None
    accepting_fraction: float | None
    timing: Literal["minute_start_nodes_0_to_T_minus_1; endpoint_T_not_an_extra_minute"] = (
        "minute_start_nodes_0_to_T_minus_1; endpoint_T_not_an_extra_minute"
    )


class ConstraintMarginSummary(ExperimentValue):
    constraint: str
    unit: str
    tolerance: float = Field(ge=0)
    minimum: float | None
    worst_minute: float | None
    worst_entity: str | None
    maximum_violation: float | None
    sampled_violation_seconds: float | None = Field(ge=0)
    unknown_seconds: float = Field(ge=0)
    observed_samples: int = Field(ge=0)
    unknown_samples: int = Field(ge=0)
    scope: Literal[
        "sampled_actual; duration_trapezoidal_not_continuous_proof",
        "minute_transition",
        "declared_linear_energy_extrema; duration_not_computed",
    ]


class PaperAssessment(ExperimentValue):
    # V1 remains readable with its historical full+unoccupied admission metric.
    # New evaluations explicitly select V2, which also requires terminal standby.
    version: Literal["paper-observation-assessment-v1", "paper-observation-assessment-v2"] = (
        "paper-observation-assessment-v1"
    )
    input_sha256: str
    evaluator_source_sha256: str | None = None
    result_sha256: str
    regions: tuple[str, ...]
    reserve_mw: tuple[float, ...]
    network_sha256: str
    grid_context_sha256: str
    observation_mode: Literal["declared_model", "independent_object"] = "declared_model"
    grid_deadline_minute: int | None
    observation_minutes: int = Field(ge=1)
    evaluation_budget_seconds_per_node: float = Field(gt=0)
    nodes: tuple[ReadinessNode, ...]
    tasks: tuple[RecoveryMilestone, ...]
    availability: AvailabilitySummary
    margins: tuple[ConstraintMarginSummary, ...]
    task_physical_success: AssessmentVerdict
    e5_relative_1pct_return_success: AssessmentVerdict
    strict_control_success: AssessmentVerdict
    certificate_scope: Literal["frozen_declared_model; not_independent_object_validation"] = (
        "frozen_declared_model; not_independent_object_validation"
    )

    @model_validator(mode="after")
    def coverage(self) -> "PaperAssessment":
        if len(self.regions) != len(self.reserve_mw) or len(set(self.regions)) != len(self.regions):
            raise ValueError("reserve region axes differ")
        if self.observation_mode == "independent_object" and any(
            n.full == "passed" for n in self.nodes
        ):
            raise ValueError("independent object cannot inherit declared-model guarantee")
        if tuple(n.minute for n in self.nodes) != tuple(range(self.observation_minutes + 1)):
            raise ValueError("assessment requires every control node including final endpoint")
        if any(
            len(n.energy) != len(self.regions) or len(n.power) != len(self.regions)
            for n in self.nodes
        ):
            raise ValueError("readiness region axes differ")
        if self.availability.observed_minutes != self.observation_minutes:
            raise ValueError("availability denominator differs")
        counted = self.nodes[:-1]
        expected = (
            sum(n.full == "passed" for n in counted),
            sum(n.full == "failed" for n in counted),
            sum(n.full == "unknown" for n in counted),
            sum(n.occupied for n in counted),
            sum(n.accepting_new_request == "passed" for n in counted),
        )
        actual = self.availability
        if expected != (
            actual.certified_minutes,
            actual.failed_minutes,
            actual.unknown_minutes,
            actual.occupied_minutes,
            actual.accepting_minutes,
        ):
            raise ValueError("availability counts contradict observed nodes")
        if (
            actual.certified_fraction != expected[0] / self.observation_minutes
            or actual.accepting_fraction != expected[4] / self.observation_minutes
        ):
            raise ValueError("availability fractions contradict denominator")
        return self


class PairedCostSubset(ExperimentValue):
    criterion: Literal[
        "task_physical_success",
        "e5_relative_1pct_return_success",
        "strict_control_success",
    ]
    both_successful: int = Field(ge=0)
    complete_cost_pairs: int = Field(ge=0)
    missing_cost_pairs: int = Field(ge=0)
    difference_mean_cny: float | None
    difference_ci95_cny: tuple[float, float] | None
    paired_seeds: tuple[int, ...]

    @model_validator(mode="after")
    def counts(self) -> "PairedCostSubset":
        if (
            self.both_successful != self.complete_cost_pairs + self.missing_cost_pairs
            or self.complete_cost_pairs != len(set(self.paired_seeds))
        ):
            raise ValueError("paired cost subset counts differ")
        if (self.complete_cost_pairs > 0) != (
            self.difference_mean_cny is not None and self.difference_ci95_cny is not None
        ):
            raise ValueError("empty cost subset cannot have an estimate")
        return self
