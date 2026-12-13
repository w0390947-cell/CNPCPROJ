# pyright: strict
"""Explicit finite-library experiment contracts, independent of solver SDKs."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.modules.power_flow.contracts import ACPointObservation
from oilfield_energy.modules.resources.contracts import TubeCommand, TubeState
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterReserveEvent,
    ClusterSafetyDomain,
    CoordinationRecoveryReport,
    RegionalExecution,
    ReserveActivationCommand,
    ReserveClusterCertificate,
    ReserveDeliveryObservation,
)

from .contracts_assessment import ConstraintMarginSummary as ConstraintMarginSummary
from .contracts_assessment import PairedCostSubset as PairedCostSubset
from .contracts_assessment import PaperAssessment as PaperAssessment
from .contracts_boundary import (
    NetworkBoundaryResult as NetworkBoundaryResult,
)
from .contracts_boundary import (
    NetworkBoundaryScan as NetworkBoundaryScan,
)
from .contracts_catalog import (
    Claim as Claim,
)
from .contracts_catalog import (
    ExperimentCoverage as ExperimentCoverage,
)
from .contracts_catalog import (
    PaperCoverage as PaperCoverage,
)
from .contracts_catalog import (
    PhaseOneScenario as PhaseOneScenario,
)
from .contracts_catalog import (
    PreparationRequest as PreparationRequest,
)
from .contracts_catalog import (
    ScenarioSpec as ScenarioSpec,
)
from .contracts_catalog import (
    ServiceFamily as ServiceFamily,
)
from .contracts_comparison import ComparisonIdentity as ComparisonIdentity
from .contracts_comparison import StudyComparison as StudyComparison
from .contracts_experiment import (
    ExperimentFault,
    ForecastRelease,
)
from .contracts_experiment import (
    Profile as Profile,
)
from .contracts_experiment import (
    ServiceRequest as ServiceRequest,
)
from .contracts_experiment import (
    TemporalPrefixFamily as TemporalPrefixFamily,
)
from .contracts_metrics import MetricValue as MetricValue
from .contracts_metrics import PairedPaperMetrics as PairedPaperMetrics
from .contracts_metrics import PaperRunMetrics as PaperRunMetrics
from .contracts_paths import ReserveTrial, TrialPath
from .contracts_paths import TrialStep as TrialStep
from .contracts_preparation import PaperPreparation as PaperPreparation
from .contracts_reference import ConvexReferenceResult as ConvexReferenceResult
from .contracts_refinement import ObjectRefinementResult as ObjectRefinementResult
from .contracts_service_metrics import ServiceAssessment as ServiceAssessment
from .contracts_summary import PaperSummary as PaperSummary

Method = Literal["P-common", "B1-common", "B2-common", "B3-common"]
Verdict = Literal["passed", "failed", "unknown"]
Commands = tuple[TubeCommand, ...]


class Value(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class StoragePrefixGrid(Value):
    """Finite command grid, not a physical feasibility or coverage certificate."""

    version: Literal["storage-prefix-grid-v1"] = "storage-prefix-grid-v1"
    fractions: tuple[float, ...] = (-0.1, 0.0, 0.1)
    durations_minutes: tuple[int, ...] = (1,)
    max_prefixes: int = Field(default=4096, ge=1, le=65536)

    @model_validator(mode="after")
    def ordered_grid(self) -> "StoragePrefixGrid":
        if (
            not self.fractions
            or tuple(sorted(set(self.fractions))) != self.fractions
            or 0.0 not in self.fractions
            or any(abs(x) > 1 for x in self.fractions)
        ):
            raise ValueError(
                "fractions must be sorted, unique, in [-1, 1], and include zero"
            )
        if (
            not self.durations_minutes
            or tuple(sorted(set(self.durations_minutes))) != self.durations_minutes
            or any(not 1 <= x <= 60 for x in self.durations_minutes)
        ):
            raise ValueError("durations must be sorted unique integers in [1, 60]")
        return self


class PrefixGridManifest(Value):
    version: Literal["prefix-grid-manifest-v1"] = "prefix-grid-manifest-v1"
    grid: StoragePrefixGrid
    domain_id: str
    anchor: Commands
    storage_axes: tuple[tuple[str, str], ...]
    requested_count: int
    distinct_count: int
    prefixes_sha256: str
    scope: Literal["constant_storage_commands_fixed_other_channels"] = (
        "constant_storage_commands_fixed_other_channels"
    )


class DeadlineTask(Value):
    task_id: str = Field(min_length=1)
    region: str = Field(min_length=1)
    direction: Literal["up", "down"]
    released_minute: int = Field(ge=0)
    deadline_minute: int = Field(ge=0)
    required_mw: float = Field(gt=0)
    replaces_task_id: str | None = None

    @model_validator(mode="after")
    def clock(self) -> "DeadlineTask":
        if self.deadline_minute < self.released_minute:
            raise ValueError("deadline precedes release")
        return self


class TaskResult(Value):
    task: DeadlineTask
    first_full_minute: int | None = None
    first_full_witness: ClusterReserveEvent | None = None
    deadline_verdict: Verdict | None = None
    evaluated_minute: int | None = None
    reason: str = ""
    deadline_witness: ClusterReserveEvent | None = None


class StudySettings(Value):
    version: Literal[
        "deadline-full-call-study-v1",
        "deadline-full-call-study-v2",
        "deadline-full-call-study-v3",
    ] = "deadline-full-call-study-v3"
    profile: Profile = "full"
    horizon_minutes: int = Field(default=240, ge=1)
    planning_interval_minutes: int = Field(default=5, ge=1)
    decision_budget_seconds: float = Field(default=45, gt=0)
    evaluation_budget_seconds: float = Field(default=45, gt=0)
    initialization_budget_seconds: float = Field(default=3600, gt=0)
    sampling_seconds: int = Field(default=1, ge=1, le=60)
    throughput_cny_per_mwh: float = Field(default=70, ge=0)
    curtailment_cny_per_mwh: float = Field(default=520, ge=0)
    mode: Literal["quality", "deadline_discard"] = "quality"
    emergency: Literal["zero_storage_hold_others_v1"] = "zero_storage_hold_others_v1"

    @model_validator(mode="after")
    def sampling(self) -> "StudySettings":
        if 60 % self.sampling_seconds:
            raise ValueError("sampling must divide one minute")
        return self


class StudyInput(Value):
    run_id: str = Field(min_length=1)
    seed: int = Field(ge=0)
    domain: ClusterSafetyDomain
    terminal: Commands
    tasks: tuple[DeadlineTask, ...] = ()
    # Each prefix is an open-loop action sequence; the same list is offered to all.
    prefixes: tuple[tuple[Commands, ...], ...]
    observations: tuple[tuple[ClusterForecast, ...], ...]
    prices_cny_per_mwh: tuple[float, ...]
    forecast_prices_cny_per_mwh: tuple[float, ...] = ()
    settings: StudySettings = Field(default_factory=StudySettings)
    candidate_source: str = Field(min_length=1)
    candidate_configuration_sha256: str = ""
    forecast_releases: tuple[ForecastRelease, ...] = ()
    faults: tuple[ExperimentFault, ...] = ()
    preparation_notes: tuple[str, ...] = ()
    service_requests: tuple[ServiceRequest, ...] = ()

    @model_validator(mode="after")
    def axes(self) -> "StudyInput":
        n = len(self.domain.regions)
        if self.service_requests:
            product, delivery = self.domain.reserve_policy, self.domain.delivery_policy
            if product is None or delivery is None or self.tasks:
                raise ValueError(
                    "E5 requires declared service and a separate standby experiment without recovery deadlines"
                )
            if len({c.call_id for c in self.service_requests}) != len(
                self.service_requests
            ):
                raise ValueError("duplicate service offer ID")
            for call in self.service_requests:
                if (
                    len(call.requests_mw)
                    != product.support_minutes + delivery.response_minutes
                    or call.start_minute + len(call.requests_mw)
                    > len(self.observations)
                ):
                    raise ValueError("service duration or observed horizon differs")
                previous = (0.0,) * n
                for row in call.requests_mw:
                    if len(row) != n or any(
                        abs(a) > r.required_reserve_mw + 1e-12
                        or abs(a - b)
                        > delivery.activation_slew_fraction_per_minute
                        * r.required_reserve_mw
                        + 1e-12
                        for a, b, r in zip(
                            row, previous, self.domain.regions, strict=True
                        )
                    ):
                        raise ValueError(
                            "service request exceeds declared amplitude/slew"
                        )
                    previous = row
        releases = [r.minute for r in self.forecast_releases]
        if releases != sorted(set(releases)) or any(
            k >= len(self.observations) for k in releases
        ):
            raise ValueError(
                "forecast releases must be ordered unique observed clock nodes"
            )
        if any(f.end_minute > len(self.observations) for f in self.faults):
            raise ValueError("fault extends beyond observed run")
        if any(r.devices.step_minutes != 1 for r in self.domain.regions):
            raise ValueError("this experiment requires a one-minute control model")
        names = {r.region for r in self.domain.regions}
        if not self.prefixes or not self.observations or len(self.terminal) != n:
            raise ValueError("study requires terminal, common library and observations")
        if len(self.prices_cny_per_mwh) != len(self.observations):
            raise ValueError("price and observation axes differ")
        if len({t.task_id for t in self.tasks}) != len(self.tasks):
            raise ValueError("task IDs must be unique, including enhanced commitments")
        by_id = {t.task_id: t for t in self.tasks}
        for task in self.tasks:
            if task.replaces_task_id is not None:
                original = by_id.get(task.replaces_task_id)
                if original is None or original.released_minute >= task.released_minute:
                    raise ValueError(
                        "enhanced obligation must reference an earlier task"
                    )
        if any(t.region not in names for t in self.tasks):
            raise ValueError("task region is outside the physical object")
        if any(len(row) != n for row in self.observations) or any(
            len(u) != n for prefix in self.prefixes for u in prefix
        ):
            raise ValueError("command/observation region axes differ")
        if any(t.deadline_minute > len(self.observations) for t in self.tasks):
            raise ValueError(
                "observations must cover every original deadline, including next day"
            )
        return self


class Frame(Value):
    minute: int = Field(ge=0)
    states: tuple[TubeState, ...]
    tasks: tuple[DeadlineTask, ...]
    observed: tuple[ClusterForecast, ...]
    forecast_release: ForecastRelease | None = None


class DeadlineProof(Value):
    task_id: str
    verdict: Verdict
    reason: str = ""
    full_event: ClusterReserveEvent | None = None
    ablated_event: ReserveTrial | None = None


class CandidateProposal(Value):
    """Proposal provenance; never an execution or deadline certificate."""

    commands: Commands | None
    source: str = Field(min_length=1)
    reason: str = ""
    frame_sha256: str = ""
    configuration_sha256: str = ""
    window_end_minute: int | None = None
    planning_step_minutes: int | None = None
    admm_iterations: int = Field(default=0, ge=0)
    objective_weights: tuple[tuple[str, float], ...] = ()
    plans: tuple[RegionalExecution, ...] = ()
    recovery: CoordinationRecoveryReport | None = None


class PlanOption(Value):
    plan_id: str
    path: TrialPath
    objective_upper_cny: float
    basic: tuple[DeadlineProof, ...]
    full: tuple[DeadlineProof, ...]


class PrefixAudit(Value):
    prefix_id: str
    prefix: tuple[Commands, ...]
    physical: Literal["passed", "unknown", "not_checked"] = "not_checked"
    basic_tasks: Literal["passed", "unknown", "not_checked"] = "not_checked"
    full_tasks: Literal["passed", "unknown", "not_checked"] = "not_checked"
    reason: str = ""
    objective_upper_cny: float | None = None
    path: TrialPath | None = None
    basic_proofs: tuple[DeadlineProof, ...] = ()
    full_proofs: tuple[DeadlineProof, ...] = ()


class LibraryAudit(Value):
    version: Literal["common-library-audit-v1"] = "common-library-audit-v1"
    scope: Literal["explicit_prefix_common_state_no_candidate"] = (
        "explicit_prefix_common_state_no_candidate"
    )
    input_sha256: str
    frame: Frame
    frame_sha256: str
    prefixes_sha256: str
    budget_seconds: float = Field(gt=0)
    elapsed_seconds: float = Field(ge=0)
    exhausted: bool
    entries: tuple[PrefixAudit, ...]
    # Best verified surrogate among the checked paths, not a global lower bound.
    best_physical_upper_cny: float | None = None
    best_basic_upper_cny: float | None = None
    best_full_upper_cny: float | None = None
    publication_ready: Literal[False] = False


class TaskAudit(Value):
    minute: int = Field(ge=0)
    # Full witnesses are persisted at first positive observation and deadline.
    # Intermediate verdicts retain the observation history without duplicating them.
    proofs: tuple[DeadlineProof, ...]


class Selection(Value):
    index: int | None = None
    status: str
    lower_bound: float | None = None
    upper_bound: float | None = None
    scope: Literal["finite_common_library_only"] = "finite_common_library_only"


class Decision(Value):
    method: Method
    minute: int
    command: Commands | None
    source: Literal[
        "economic", "corrected", "backup", "terminal", "emergency", "reserve"
    ]
    path: TrialPath | None = None
    selection: Selection | None = None
    elapsed_seconds: float = Field(ge=0)
    library_id: str
    options_built: int = Field(ge=0)
    reason: str = ""
    deadline_proofs: tuple[DeadlineProof, ...] = ()
    candidate: CandidateProposal | None = None


class ObjectSample(Value):
    second: int = Field(ge=0, le=60)
    states: tuple[TubeState, ...]
    networks: tuple[ACPointObservation | None, ...]


class PhysicalStep(Value):
    """Controller-independent observation of the shared physical object."""

    minute: int
    before: tuple[TubeState, ...]
    after: tuple[TubeState, ...]
    physical_verdict: Verdict
    violations: tuple[str, ...] = ()
    network_reason: str = ""
    purchase_cny: float | None = None
    curtailment_cny: float
    throughput_cny: float
    samples: tuple[ObjectSample, ...] = ()
    max_voltage_excess_pu: float = Field(default=0, ge=0)
    max_branch_excess_mva: float = Field(default=0, ge=0)
    max_energy_excess_mwh: float = Field(default=0, ge=0)
    sampled_violation_seconds: float = Field(default=0, ge=0, le=60)
    sampled_ac_unknown_seconds: float = Field(default=0, ge=0, le=60)


class StepResult(PhysicalStep):
    decision: Decision
    service_withdrawn: bool


class ServiceTick(Value):
    minute: int
    activation: tuple[ReserveActivationCommand, ...]
    delivery: tuple[ReserveDeliveryObservation, ...]
    physical: Verdict


class ServiceReturnCheck(Value):
    minute: int = Field(ge=0)
    full_verdict: Literal["passed", "unknown"]
    in_terminal: bool
    elapsed_seconds: float = Field(ge=0)
    reason: str = ""


class ServiceRecord(Value):
    call_id: str
    start_minute: int
    end_minute: int
    accepted: bool
    reason: str = ""
    certificate: ReserveClusterCertificate | None = None
    return_path: TrialPath | None = None
    ticks: tuple[ServiceTick, ...] = ()
    first_full_minute: int | None = None
    returned_minute: int | None = None
    released_minute: int | None = None
    complete_delivery: bool = False
    return_checks: tuple[ServiceReturnCheck, ...] = ()


class StudyResult(Value):
    version: Literal[
        "deadline-full-call-result-v1",
        "deadline-full-call-result-v2",
        "deadline-full-call-result-v3",
    ] = "deadline-full-call-result-v3"
    run_id: str
    method: Method
    seed: int
    input_sha256: str
    domain_id: str
    candidate_source: str
    initialization_seconds: float = Field(ge=0)
    initial_path: TrialPath | None = None
    initial_deadline_proofs: tuple[DeadlineProof, ...] = ()
    steps: tuple[StepResult, ...]
    tasks: tuple[TaskResult, ...]
    task_audits: tuple[TaskAudit, ...]
    total_cost_cny: float | None
    end_energy_mwh: tuple[float, ...]
    effective_configuration: tuple[str, ...]
    publication_ready: Literal[False] = False
    limitations: tuple[str, ...]
    service_records: tuple[ServiceRecord, ...] = ()
    fault_initialization_verified: bool | None = None


class Evaluation(Value):
    """One independent run is one statistical unit; unknowns remain explicit."""

    method: Method
    object_minutes: int = Field(ge=0)
    deadline_passed: int = Field(ge=0)
    deadline_failed: int = Field(ge=0)
    deadline_unknown: int = Field(ge=0)
    physical_failed_minutes: int = Field(ge=0)
    physical_unknown_minutes: int = Field(ge=0)
    service_withdrawn_minutes: int = Field(ge=0)
    complete_bill_cny: float | None
    inventory_change_mwh: tuple[float, ...]
    max_voltage_excess_pu: float = Field(ge=0)
    max_branch_excess_mva: float = Field(ge=0)
    max_energy_excess_mwh: float = Field(ge=0)
    sampled_violation_seconds: float = Field(ge=0)
    sampled_ac_unknown_seconds: float = Field(ge=0)
    all_obligations_and_physics_certified: bool
    publication_ready: Literal[False] = False
    external_offers: int = Field(default=0, ge=0)
    accepted_offers: int = Field(default=0, ge=0)
    completely_delivered_offers: int = Field(default=0, ge=0)
    returned_offers: int = Field(default=0, ge=0)


class StrengthCheck(Value):
    method: Method
    decision: Decision
    expected_best_cny: float | None
    selected_gap_cny: float | None
    verdict: Literal["passed", "failed", "unknown"]
    reason: str


class StrengthReport(Value):
    version: Literal["common-strength-v1"] = "common-strength-v1"
    scope: Literal["finite_common_family_exhaustive_reference"] = (
        "finite_common_family_exhaustive_reference"
    )
    audit: LibraryAudit
    candidate: CandidateProposal
    checks: tuple[StrengthCheck, ...]
    accepted: bool
    candidate_generation_seconds: float = Field(default=0, ge=0)
    publication_ready: Literal[False] = False


class ServiceClaim(Value):
    frame: Frame
    basic_device_claim: bool
    full_verdict: Literal["passed", "unknown"]
    admissions: tuple[tuple[str, bool, str], ...]
    current_network: Literal["passed", "unknown"]
    network_reason: str = ""
