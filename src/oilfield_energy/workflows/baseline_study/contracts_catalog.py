# pyright: strict
"""Scenario and coverage contracts; no catalog construction or solver imports."""

from typing import Generic, Literal, TypeVar

from pydantic import Field

from .contracts_experiment import (
    ExperimentFault,
    ExperimentValue,
    ForecastRelease,
    Profile,
)

ExperimentId = Literal["E1", "E2", "E3", "E4", "E5"]
ServiceFamily = Literal[
    "positive", "negative", "reversal", "alternating", "random_walk"
]
Claim = Literal[
    "large-regional-network", "flexibility-domain-superiority", "risk-precision"
]


ExperimentT = TypeVar("ExperimentT", bound=str)


class _ScenarioFields(ExperimentValue, Generic[ExperimentT]):
    case_id: str
    experiment: ExperimentT
    execution_minutes: int
    source_minutes: int
    deadline_minute: int = 15
    update_minutes: int = 15
    low_energy: bool = True
    branch_limit_mva: float | None = None
    cluster_limit_mw: float | None = None
    releases: tuple[ForecastRelease, ...] = ()
    faults: tuple[ExperimentFault, ...] = ()
    added_task: bool = False
    enhanced_task: bool = False


class ScenarioSpec(_ScenarioFields[ExperimentId]):
    pass


class PhaseOneScenario(_ScenarioFields[Literal["E1", "E2", "E3", "E4"]]):
    pass


class PreparationRequest(ExperimentValue):
    case_id: str = Field(min_length=1)
    profile: Profile = "full"
    seed: int = Field(default=10001, ge=0)
    request_family: ServiceFamily = "positive"
    opposite: bool = False
    second_minute: int | None = Field(default=None, ge=0)
    state_claims: bool = False


class ExperimentCoverage(ExperimentValue):
    requirement_id: str
    title: str
    scope: Literal["required", "conditional"] = "required"
    claim: Claim | None = None
    included: bool = True
    implementation: Literal["partial", "not_implemented", "review_required"]
    case_ids: tuple[str, ...] = ()
    profiles: tuple[Profile, ...] = ()
    gaps: tuple[str, ...]
    formal_evidence: Literal["not_recorded"] = "not_recorded"


class PaperCoverage(ExperimentValue):
    version: Literal["paper-experiment-coverage-v1"] = "paper-experiment-coverage-v1"
    specification: str = "docs/油田多微电网论文_基线与算例实验方案.html"
    specification_version: Literal["1.1"] = "1.1"
    selected_claims: tuple[Claim, ...] = ()
    data_policy: Literal["reproducible-synthetic"] = "reproducible-synthetic"
    executable_methods: tuple[str, ...] = (
        "P-common",
        "B1-common",
        "B2-common",
        "B3-common",
    )
    requirements: tuple[ExperimentCoverage, ...]
    publication_ready: Literal[False] = False
