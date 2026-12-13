"""Immutable MW/MWh/CNY values; no solver or transport dependencies."""

from dataclasses import dataclass, field
from math import exp, isclose, isfinite
from numbers import Real
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from .contracts_ac_recovery import (
    ACRecoveryAttempt as ACRecoveryAttempt,
)
from .contracts_ac_recovery import (
    ACRecoveryEvidence as ACRecoveryEvidence,
)
from .contracts_ac_recovery import (
    ACRecoveryPhase as ACRecoveryPhase,
)
from .contracts_ac_recovery import (
    ACRecoveryPolicy as ACRecoveryPolicy,
)
from .contracts_dlr import (
    DLRCycleRequest as DLRCycleRequest,
)
from .contracts_dlr import (
    DLRCycleResult as DLRCycleResult,
)
from .contracts_dlr import DLRDevice as DLRDevice
from .contracts_dlr import DLRPacket as DLRPacket
from .contracts_dlr_directional import (
    DirectionalCycleRequest as DirectionalCycleRequest,
)
from .contracts_dlr_directional import (
    DirectionalCycleResult as DirectionalCycleResult,
)
from .contracts_dlr_directional import (
    DirectionalPacket as DirectionalPacket,
)
from .contracts_dlr_directional import (
    DLRStorage as DLRStorage,
)
from .contracts_feeder_active import (
    FeederActiveHorizon as FeederActiveHorizon,
)
from .contracts_feeder_active import (
    FeederActiveLoad as FeederActiveLoad,
)
from .contracts_feeder_active import (
    FeederActivePlan as FeederActivePlan,
)
from .contracts_feeder_active import (
    FeederActiveSettings as FeederActiveSettings,
)
from .contracts_feeder_active import (
    FeederClippingMode as FeederClippingMode,
)
from .contracts_feeder_active import (
    ObservedActiveInputs as ObservedActiveInputs,
)
from .contracts_feeder_active import (
    SlotStorageSchedule as SlotStorageSchedule,
)
from .contracts_feeder_redispatch import FeederRedispatchWindow as FeederRedispatchWindow
from .contracts_hourly import (
    PURCHASE_ENERGY_TOLERANCE_MWH as PURCHASE_ENERGY_TOLERANCE_MWH,
)
from .contracts_hourly import (
    ClusterIntervalDispatchInput as ClusterIntervalDispatchInput,
)
from .contracts_hourly import (
    ClusterIntervalDispatchSolution as ClusterIntervalDispatchSolution,
)
from .contracts_hourly import (
    ClusterIntervalObjective as ClusterIntervalObjective,
)
from .contracts_hourly import (
    IntervalBranch as IntervalBranch,
)
from .contracts_hourly import (
    IntervalDispatchInput as IntervalDispatchInput,
)
from .contracts_hourly import (
    IntervalDispatchSolution as IntervalDispatchSolution,
)
from .contracts_hourly import (
    IntervalLoadMargin as IntervalLoadMargin,
)
from .contracts_hourly import (
    IntervalLoadPoint as IntervalLoadPoint,
)
from .contracts_hourly import (
    IntervalNetworkReserve as IntervalNetworkReserve,
)
from .contracts_hourly import (
    IntervalNoSolution as IntervalNoSolution,
)
from .contracts_hourly import (
    IntervalPccTarget as IntervalPccTarget,
)
from .contracts_hourly import (
    IntervalRenewable as IntervalRenewable,
)
from .contracts_hourly import (
    IntervalStorage as IntervalStorage,
)
from .contracts_hourly import (
    IntervalSvg as IntervalSvg,
)
from .contracts_hourly import (
    LoadDeviation as LoadDeviation,
)
from .contracts_hourly import (
    RegionalLossVoltageOption as RegionalLossVoltageOption,
)
from .contracts_hourly import (
    SingleEconomicObjective as SingleEconomicObjective,
)
from .contracts_hourly import (
    StorageEnergyCheckpoint as StorageEnergyCheckpoint,
)
from .contracts_hourly import (
    UncertifiedIntervalPlan as UncertifiedIntervalPlan,
)
from .contracts_legacy_result import DispatchAssessment as DispatchAssessment
from .contracts_legacy_result import OptimizationResult as OptimizationResult
from .contracts_legacy_result import RegionalDispatchLimits as RegionalDispatchLimits
from .contracts_linear_dispatch import CommandNetworkResponse as CommandNetworkResponse
from .contracts_linear_dispatch import LinearDispatchInput as LinearDispatchInput
from .contracts_network import (
    JointNetworkEvidence as JointNetworkEvidence,
)
from .contracts_network import (
    JointNetworkTarget as JointNetworkTarget,
)
from .contracts_network import (
    NetworkCoordinationPolicy as NetworkCoordinationPolicy,
)
from .contracts_pq import (
    JOINT_PQ_MODEL as JOINT_PQ_MODEL,
)
from .contracts_pq import (
    PQPlanningInput as PQPlanningInput,
)
from .contracts_pq import (
    PQPlanningWitness as PQPlanningWitness,
)
from .contracts_renewable import LossCapLimit as LossCapLimit
from .contracts_renewable import RenewableLossFloor as RenewableLossFloor
from .contracts_renewable import RenewablePlanningRequest as RenewablePlanningRequest
from .contracts_renewable import RenewablePlanningTopology as RenewablePlanningTopology
from .contracts_renewable import SegmentedRenewableCorrection as SegmentedRenewableCorrection
from .contracts_reserve import ReserveDeliveryPolicy as ReserveDeliveryPolicy
from .contracts_reserve import ReserveRecoveryTask as ReserveRecoveryTask
from .contracts_resource_schedule import (
    ResourceSchedule as ResourceSchedule,
)
from .contracts_resource_schedule import (
    ResourceType as ResourceType,
)
from .contracts_resource_schedule import (
    validate_resource_schedules as validate_resource_schedules,
)
from .contracts_safcf import EnergySoftBounds as EnergySoftBounds
from .contracts_safcf import FutureCostCut as FutureCostCut
from .contracts_safcf import PiecewiseFutureCost as PiecewiseFutureCost
from .contracts_safcf import RecourseEstimate as RecourseEstimate
from .contracts_safcf import (
    SAFCFDecision as SAFCFDecision,
)
from .contracts_safcf import (
    SAFCFDecisionInput as SAFCFDecisionInput,
)
from .contracts_safcf import SAFCFTraining as SAFCFTraining
from .contracts_safcf import StorageRecourse as StorageRecourse
from .contracts_safcf_study import (
    SAFCFPriceForecastSettings as SAFCFPriceForecastSettings,
)
from .contracts_safcf_study import (
    SAFCFPriceScenario as SAFCFPriceScenario,
)
from .contracts_safcf_study import (
    SAFCFRecoveryModel as SAFCFRecoveryModel,
)
from .contracts_safcf_study import (
    SAFCFRecoveryResult as SAFCFRecoveryResult,
)
from .contracts_safcf_study import (
    SAFCFRecoverySettings as SAFCFRecoverySettings,
)
from .contracts_safcf_study import (
    SAFCFRecoveryTraining as SAFCFRecoveryTraining,
)
from .contracts_safcf_study import (
    SAFCFRunRequest as SAFCFRunRequest,
)
from .contracts_safcf_study import (
    SAFCFTrainingRequest as SAFCFTrainingRequest,
)
from .contracts_safcf_study import (
    SAFCFValidationRequest as SAFCFValidationRequest,
)
from .contracts_safcf_study import (
    SAFCFWeightValidation as SAFCFWeightValidation,
)
from .contracts_security import (
    PlanningSecurityConfig as PlanningSecurityConfig,
)
from .contracts_security import (
    PlanningSecurityTrajectory as PlanningSecurityTrajectory,
)
from .contracts_security import (
    SecurityThresholdInput as SecurityThresholdInput,
)
from .contracts_security import (
    SecurityThresholds as SecurityThresholds,
)
from .contracts_storage_window import StorageWindowTarget as StorageWindowTarget

ACCOUNTING_VERSION = "dispatch-economics-v2"


@dataclass(frozen=True)
class FixedShuntReference:
    """One bus's signed nominal and voltage-dependent reference injection, Mvar.

    Capacitive injection is positive; inductive injection is negative. Only
    buses with nonzero resolved nominal injection belong in this value.
    """

    bus_id: str
    nominal_q_mvar: float
    q_mvar: tuple[float, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "q_mvar", tuple(self.q_mvar))
        if (
            not self.bus_id.strip()
            or not isinstance(self.nominal_q_mvar, Real)
            or not isfinite(self.nominal_q_mvar)
            or self.nominal_q_mvar == 0
            or not self.q_mvar
            or any(
                not isinstance(q, Real)
                or not isfinite(q)
                or q * self.nominal_q_mvar <= 0
                for q in self.q_mvar
            )
        ):
            raise ValueError(
                "fixed shunt reference requires finite Q at positive voltage"
            )


@dataclass(frozen=True)
class CoordinationNetworkCalibration:
    """Immutable chronological reference data, not a network feasibility certificate.

    Losses are nonnegative series MW/Mvar. Shunts are separate signed injections
    at the reference voltages. All trajectories have the same interval axis.
    See docs/modeling/Coordination_Network_Calibration.md.
    """

    p_loss_mw: tuple[float, ...]
    q_loss_mvar: tuple[float, ...]
    fixed_shunts: tuple[FixedShuntReference, ...] = ()
    version: Literal["coordination-network-calibration-v1"] = field(
        default="coordination-network-calibration-v1", kw_only=True
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "p_loss_mw", tuple(self.p_loss_mw))
        object.__setattr__(self, "q_loss_mvar", tuple(self.q_loss_mvar))
        object.__setattr__(self, "fixed_shunts", tuple(self.fixed_shunts))
        steps = len(self.p_loss_mw)
        if (
            self.version != "coordination-network-calibration-v1"
            or not steps
            or len(self.q_loss_mvar) != steps
            or any(
                not isinstance(v, Real) or not isfinite(v) or v < 0
                for v in (*self.p_loss_mw, *self.q_loss_mvar)
            )
            or len({s.bus_id for s in self.fixed_shunts}) != len(self.fixed_shunts)
            or any(len(s.q_mvar) != steps for s in self.fixed_shunts)
        ):
            raise ValueError(
                "network calibration requires aligned finite series and unique buses"
            )


class CoordinationRecoveryPolicy(BaseModel):
    """Bounded regional calibration feedback, not a recursive feasibility proof."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["coordination-recovery-v1"] = "coordination-recovery-v1"
    max_recoordinations: int = Field(default=3, ge=0, le=8, strict=True)
    calibration_tolerance_mw: float = Field(default=1e-6, gt=0)
    calibration_tolerance_mvar: float = Field(default=1e-6, gt=0)


class NetworkCandidatePolicy(BaseModel):
    """Finite whole-trajectory search; no convex-hull or completeness claim."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["network-candidates-v1"] = "network-candidates-v1"
    max_combination_checks: int = Field(default=4096, ge=1, le=100_000, strict=True)


class RegionalNetworkCandidate(BaseModel):
    """One same-window physical witness projected onto the PCC, MW/Mvar.

    Certification and window ownership belong to the calling workflow. This
    value never certifies interpolation, extrapolation or time-slice mixing.
    The loss calibration belongs to THIS witness, not the most recent round.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    region: str = Field(min_length=1)
    source_round: int = Field(ge=1, strict=True)
    time_minutes: tuple[float, ...]
    p_mw: tuple[float, ...]
    q_mvar: tuple[float, ...]
    calibration: CoordinationNetworkCalibration

    @model_validator(mode="after")
    def aligned_trajectory(self) -> "RegionalNetworkCandidate":
        n = len(self.time_minutes)
        if (
            not self.region.strip()
            or not n
            or len(self.p_mw) != n
            or len(self.q_mvar) != n
            or len(self.calibration.p_loss_mw) != n
            or any(t < 0 for t in self.time_minutes)
            or any(b <= a for a, b in zip(self.time_minutes, self.time_minutes[1:]))
        ):
            raise ValueError("candidate requires an aligned whole-window trajectory")
        return self


class NetworkCandidateSelection(BaseModel):
    """Search evidence, never an execution/adoption certificate."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    status: Literal["selected", "no_joint_candidate", "budget_exhausted"]
    candidates: tuple[RegionalNetworkCandidate, ...] = ()
    combinations_checked: int = Field(ge=0)
    total_combinations: int = Field(ge=0)
    search_complete: bool
    normalized_reference_distance: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def selection_evidence(self) -> "NetworkCandidateSelection":
        if (
            self.combinations_checked > self.total_combinations
            or self.search_complete
            != (self.combinations_checked == self.total_combinations)
            or (self.status == "selected") != bool(self.candidates)
            or (self.status == "selected")
            != (self.normalized_reference_distance is not None)
            or len({c.region for c in self.candidates}) != len(self.candidates)
            or (self.status == "no_joint_candidate" and not self.search_complete)
            or (self.status == "budget_exhausted" and self.search_complete)
        ):
            raise ValueError("inconsistent finite candidate search evidence")
        return self


MAX_SOLVE_BUDGET_SECONDS = 1800


class ComputationQualityPolicy(BaseModel):
    """Bounded offline solve budgets, not physical tolerances or a global optimum claim."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["quality-first-v1"] = "quality-first-v1"
    solve_seconds: tuple[float, ...] = (180.0, 600.0, 1800.0)
    admm_iterations: tuple[int, ...] = (360, 720, 1000)
    relative_gap: float = Field(default=1e-4, gt=0, lt=1)

    @model_validator(mode="after")
    def bounded_budgets(self) -> "ComputationQualityPolicy":
        for values, cap in ((self.solve_seconds, MAX_SOLVE_BUDGET_SECONDS), (self.admm_iterations, 1000)):
            if (
                not values
                or len(values) > 3
                or any(not isfinite(v) or v <= 0 or v > cap for v in values)
                or any(a >= b for a, b in zip(values, values[1:]))
            ):
                raise ValueError(
                    "quality budgets must be positive, increasing and bounded"
                )
        return self


class OptimizationAttempt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    budget_seconds: float = Field(gt=0)
    solver_status: str
    feasible: bool
    objective_cny: float | None = None
    relative_gap: float | None = Field(default=None, ge=0)
    model_lower_bound_cny: float | None = Field(default=None, exclude_if=lambda v: v is None)
    model_digest: str | None = Field(default=None, exclude_if=lambda v: v is None)
    budget_exhausted: bool = Field(default=False, exclude_if=lambda v: not v)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    objective_mwh: float | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    model_lower_bound_mwh: float | None = Field(default=None, exclude_if=lambda v: v is None)
    forecast_purchased_mwh: float | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    secondary_status: Literal["accepted", "rejected", "no_time"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


class OptimizationQuality(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    status: Literal["satisfied", "budget_exhausted", "infeasible", "stopped"]
    target_relative_gap: float = Field(gt=0)
    attempts: tuple[OptimizationAttempt, ...]
    selected_attempt: int = Field(ge=1)

    @model_validator(mode="after")
    def selected_evidence(self) -> "OptimizationQuality":
        if self.selected_attempt > len(self.attempts):
            raise ValueError("selected optimization attempt is missing")
        selected = self.attempts[self.selected_attempt - 1]
        if self.status == "satisfied" and (
            not selected.feasible
            or selected.relative_gap is None
            or selected.relative_gap > self.target_relative_gap
        ):
            raise ValueError(
                "quality requires a feasible solution with sufficient gap evidence"
            )
        return self


class AssessedIntervalPlanFailure(UncertifiedIntervalPlan):
    """A failed planning window with the quality attempts that led to its rejection."""

    def __init__(self, failure: UncertifiedIntervalPlan, quality: OptimizationQuality) -> None:
        super().__init__(str(failure), ac_assessed=failure.ac_assessed, budget_exhausted=failure.budget_exhausted)
        self.quality = quality


class CoordinationBudgetEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    iteration_budget: int = Field(ge=1)
    completed_iterations: int = Field(ge=1)
    converged: bool
    primal_residual: float = Field(ge=0)
    dual_residual: float = Field(ge=0)
    primal_tolerance: float = Field(ge=0)
    dual_tolerance: float = Field(ge=0)


class ComputationQualityReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    policy: ComputationQualityPolicy
    reference_optimizations: dict[str, tuple[OptimizationQuality, ...]]
    reference_coordination: tuple[CoordinationBudgetEvidence, ...]
    reference_ac_recovery: dict[str, ACRecoveryEvidence] = Field(default_factory=dict)
    rolling_optimizations: dict[int, OptimizationQuality] = Field(default_factory=dict[int, OptimizationQuality], exclude_if=lambda v: not v)


class ReactivePlanningPolicy(BaseModel):
    """Study Q envelope; v1 is retained for historical endpoint-only replay.

    v2 certifies a constant-command transition on the declared execution grid,
    at fixed P and capability. It does not certify feedback tracking or AC paths.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["reactive-planning-v1", "reactive-planning-v2"] = (
        "reactive-planning-v2"
    )
    reserve_fraction: float = Field(default=0.10, ge=0, lt=1)
    transition_minutes: float = Field(default=5.0, gt=0)
    source: str = "软件无功规划假设（参数随结果记录）；待现场动态与预测误差校准"


@dataclass(frozen=True)
class ReactivePlanningRow:
    """a P(t) + b Q(t) + c Q(t-1) <= upper, for one stable resource ID."""

    resource_id: str
    time_index: int
    p_coefficient: float
    q_coefficient: float
    previous_q_coefficient: float
    upper: float

    def __post_init__(self) -> None:
        if (
            not self.resource_id
            or type(self.time_index) is not int
            or self.time_index < 0
            or any(
                not isfinite(v)
                for v in (
                    self.p_coefficient,
                    self.q_coefficient,
                    self.previous_q_coefficient,
                    self.upper,
                )
            )
            or (self.time_index == 0 and self.previous_q_coefficient != 0)
        ):
            raise ValueError("invalid or noncausal reactive planning row")


@dataclass(frozen=True)
class ReactivePlanningResource:
    """Physical linear facets a*P+b*Q<=upper, with optional observed initial Q."""

    resource_id: str
    facets: tuple[tuple[float, float, float], ...]
    initial_q_mvar: float | None
    controllable: bool

    def __post_init__(self) -> None:
        if (
            not self.resource_id
            or not self.facets
            or type(self.controllable) is not bool
            or any(
                len(facet) != 3 or any(not isfinite(v) for v in facet)
                for facet in self.facets
            )
            or (self.initial_q_mvar is not None and not isfinite(self.initial_q_mvar))
        ):
            raise ValueError("invalid reactive planning resource")


class StorageReservePolicy(BaseModel):
    """Explicit study assumptions, not measured forecast-error statistics."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["storage-reserve-v1"] = "storage-reserve-v1"
    forecast_error_fraction: float = Field(default=0.02, ge=0, lt=1)
    minimum_error_mw: float = Field(default=0.05, ge=0)
    support_minutes: int = Field(default=15, ge=1)
    recovery_minutes: int = Field(default=15, ge=1)
    trigger_fraction: float = Field(default=0.5, gt=0, le=1)
    observation_tolerance_mw: float = Field(default=1e-9, ge=0)
    replan_cooldown_minutes: int = Field(default=5, ge=1)
    source: str = (
        "软件仿真备用假设（参数随结果记录）；待现场预测误差统计校准，非现场运行定值"
    )


class StorageReachabilityPolicy(BaseModel):
    """Current ramp-then-hold policy and its archived predecessor."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["storage-reachability-v1", "storage-reachability-v2"] = (
        "storage-reachability-v2"
    )
    power_tolerance_mw: float = Field(default=1e-6, gt=0)
    energy_tolerance_mwh: float = Field(default=1e-6, gt=0)


class StorageReachabilityInput(BaseModel):
    """Owned same-window initial state, physical parameters and execution clock."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    policy: StorageReachabilityPolicy
    resource_id: str = Field(min_length=1)
    start_minute: float = Field(ge=0)
    steps: int = Field(ge=1, strict=True)
    planning_minutes: float = Field(gt=0)
    execution_minutes: float = Field(gt=0)
    time_constant_minutes: float = Field(gt=0)
    ramp_mw_per_minute: float = Field(ge=0)
    maximum_power_mw: float = Field(ge=0)
    # None declares initialization at the first plan; it never means observed zero.
    initial_power_mw: float | None
    initial_energy_mwh: float
    minimum_energy_mwh: float
    maximum_energy_mwh: float
    terminal_energy_mwh: float
    terminal_tolerance_mwh: float = Field(ge=0)
    eta_charge: float = Field(gt=0, le=1)
    eta_discharge: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def physical_state(self) -> "StorageReachabilityInput":
        ratio = self.planning_minutes / self.execution_minutes
        if (
            not self.resource_id.strip()
            or (self.initial_power_mw is None and self.start_minute != 0)
            or not isfinite(ratio)
            or not isfinite(self.ramp_mw_per_minute * self.execution_minutes)
            or ratio < 1
            or not isclose(ratio, round(ratio), rel_tol=0, abs_tol=1e-9)
            or 1.0 - exp(-self.execution_minutes / self.time_constant_minutes) == 0
            or self.minimum_energy_mwh > self.maximum_energy_mwh
            or not self.minimum_energy_mwh
            <= self.terminal_energy_mwh
            <= self.maximum_energy_mwh
            or not (
                self.minimum_energy_mwh - self.policy.energy_tolerance_mwh
                <= self.initial_energy_mwh
                <= self.maximum_energy_mwh + self.policy.energy_tolerance_mwh
            )
            or (
                self.initial_power_mw is not None
                and abs(self.initial_power_mw)
                > self.maximum_power_mw + self.policy.power_tolerance_mw
            )
        ):
            raise ValueError("invalid storage state or unsupported execution grid")
        return self


@dataclass(frozen=True)
class StorageReachabilityRow:
    """a P(t) + b P(t-1) <= upper; P is actual injection, positive discharge."""

    time_index: int
    coefficient: float
    previous_coefficient: float
    upper: float


class StorageReachabilityEvidence(BaseModel):
    """Nominal command witness, not a certificate that feedback follows it."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["storage-reachability-v1", "storage-reachability-v2"] = (
        "storage-reachability-v2"
    )
    inputs: StorageReachabilityInput
    status: Literal["passed", "violated"]
    p_mw: tuple[float, ...]
    energy_mwh: tuple[float, ...]
    first_command_mw: tuple[float, ...]
    maximum_power_violation_mw: float = Field(ge=0)
    maximum_energy_violation_mwh: float = Field(ge=0)

    @model_validator(mode="after")
    def aligned_witness(self) -> "StorageReachabilityEvidence":
        if self.version != self.inputs.policy.version:
            raise ValueError("storage reachability witness and policy versions differ")
        n = self.inputs.steps
        if (
            len(self.p_mw) != n
            or len(self.energy_mwh) != n + 1
            or len(self.first_command_mw) != n
            or (self.status == "passed")
            != (
                self.maximum_power_violation_mw <= self.inputs.policy.power_tolerance_mw
                and self.maximum_energy_violation_mwh
                <= self.inputs.policy.energy_tolerance_mwh
            )
        ):
            raise ValueError("inconsistent storage reachability evidence")
        return self


@dataclass(frozen=True)
class StorageReservePlan:
    """Planning envelope only; physical energy limits remain available to feedback."""

    up_mw: tuple[float, ...]
    down_mw: tuple[float, ...]
    energy_floor_mwh: tuple[float, ...]
    energy_ceiling_mwh: tuple[float, ...]
    minimum_power_mw: tuple[float, ...]
    maximum_power_mw: tuple[float, ...]

    def __post_init__(self) -> None:
        n = len(self.up_mw)
        if (
            not n
            or any(
                len(v) != n
                for v in (
                    self.down_mw,
                    self.minimum_power_mw,
                    self.maximum_power_mw,
                )
            )
            or any(
                len(v) != n + 1
                for v in (
                    self.energy_floor_mwh,
                    self.energy_ceiling_mwh,
                )
            )
        ):
            raise ValueError("reserve trajectories must align with planning intervals")
        if any(
            not isfinite(x)
            for v in (
                self.up_mw,
                self.down_mw,
                self.energy_floor_mwh,
                self.energy_ceiling_mwh,
                self.minimum_power_mw,
                self.maximum_power_mw,
            )
            for x in v
        ):
            raise ValueError("reserve trajectories must be finite")
        if min(*self.up_mw, *self.down_mw) < 0 or any(
            lo > hi
            for lows, highs in (
                (self.energy_floor_mwh, self.energy_ceiling_mwh),
                (self.minimum_power_mw, self.maximum_power_mw),
            )
            for lo, hi in zip(lows, highs)
        ):
            raise ValueError("requested storage reserve exceeds physical capacity")


@dataclass(frozen=True)
class PCCTrackingLimits:
    """Per-interval PCC absolute errors; positive P/Q mean grid import.

    Solvers enforce p_mw/q_mvar, without adding numerical_tolerance. Independent
    checks allow only that separately recorded floating-point residual. See ADR 0021.
    """

    p_mw: float
    q_mvar: float
    numerical_tolerance: float

    def __post_init__(self) -> None:
        if any(
            not isfinite(v) or v <= 0
            for v in (self.p_mw, self.q_mvar, self.numerical_tolerance)
        ):
            raise ValueError(
                "PCC tracking limits and numerical tolerance must be finite and positive"
            )
        if self.numerical_tolerance >= min(self.p_mw, self.q_mvar):
            raise ValueError(
                "numerical tolerance must be smaller than the engineering limits"
            )

    def accepts_p(self, error_mw: float) -> bool:
        return (
            isfinite(error_mw) and 0 <= error_mw <= self.p_mw + self.numerical_tolerance
        )

    def accepts_q(self, error_mvar: float) -> bool:
        return (
            isfinite(error_mvar)
            and 0 <= error_mvar <= self.q_mvar + self.numerical_tolerance
        )


@dataclass(frozen=True)
class DispatchCapabilities:
    """One dispatch request's device participation, not physical nameplate data.

    Disabled storage provides neither active nor reactive support, matching
    existing central solvers. Its initial energy is held fixed.
    """

    storage_enabled: bool = True
    version: Literal["dispatch-capabilities-v1"] = "dispatch-capabilities-v1"

    def __post_init__(self) -> None:
        if type(self.storage_enabled) is not bool:
            raise ValueError("storage_enabled must be boolean")


@dataclass(frozen=True)
class CostRates:
    curtailment_cny_per_mwh: float
    storage_throughput_cny_per_mwh: float
    loss_cny_per_mwh: float


@dataclass(frozen=True)
class RenewableAccounting:
    """Chronological interval MW. Availability is AFTER the rated-MW bound.

    Raw predictions remain diagnostics. Excess above rated availability is not
    controllable curtailment. Tuples own their values and cannot mutate callers.
    """

    raw_available_mw: tuple[float, ...]
    available_mw: tuple[float, ...]
    nameplate_excess_mw: tuple[float, ...]
    curtailed_mw: tuple[float, ...]


@dataclass(frozen=True)
class EconomicCost:
    import_cost_cny: float
    curtailment_cost_cny: float
    storage_degradation_cost_cny: float
    loss_cost_cny: float
    economic_cost_cny: float


@dataclass(frozen=True)
class ReferenceEconomics:
    """Aggregate reference accounting, explicitly NOT regional AC realization."""

    reference: EconomicCost
    centralized_economic_cost_cny: float
    surrogate_objective_cny: float
    gap_percent: float | None
    comparison_status: Literal["comparable", "not_converged", "nonpositive_baseline"]
    accounting_version: Literal["dispatch-economics-v2"] = "dispatch-economics-v2"
    scope: Literal["aggregate_reference_with_calibrated_losses"] = (
        "aggregate_reference_with_calibrated_losses"
    )
    realized_regional_economic_cost_cny: float | None = None
    realization_status: Literal["not_computed", "computed", "unavailable"] = (
        "not_computed"
    )


@dataclass(frozen=True)
class RegionalPlanSnapshot:
    """Owned immutable values of the local solve used in an ADMM update."""

    name: str
    p_grid_mw: tuple[float, ...]
    q_grid_mvar: tuple[float, ...]
    renewable_used_mw: tuple[float, ...]
    storage_charge_mw: tuple[float, ...]
    storage_discharge_mw: tuple[float, ...]
    storage_energy_mwh: tuple[float, ...]
    q_support_mvar: tuple[float, ...]
    local_objective_cny: float
    status: str
    signal_iteration: int
    used_fallback: bool
    economic_cost: EconomicCost | None
    renewable_accounting: RenewableAccounting | None


@dataclass(frozen=True)
class CoordinationResiduals:
    primal: float
    dual: float
    primal_tolerance: float
    dual_tolerance: float


@dataclass(frozen=True)
class CoordinationSnapshot:
    """One completed barrier update; row order is the order of `regions`.

    The local plans consumed epoch k, and the new references/duals are for k+1.
    `converged` certifies the aggregate convex problem only, never execution.
    """

    epoch: int
    communication_tick: int
    converged: bool
    capabilities: DispatchCapabilities
    regions: tuple[RegionalPlanSnapshot, ...]
    p_references_mw: tuple[tuple[float, ...], ...]
    q_references_mvar: tuple[tuple[float, ...], ...]
    previous_p_references_mw: tuple[tuple[float, ...], ...]
    previous_q_references_mvar: tuple[tuple[float, ...], ...]
    dual_p: tuple[tuple[float, ...], ...]
    dual_q: tuple[tuple[float, ...], ...]
    rho: float
    residuals: CoordinationResiduals
    version: Literal["coordination-snapshot-v1"] = "coordination-snapshot-v1"


class ScheduleValue(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, allow_inf_nan=False
    )


ReplayPowerSeries = Annotated[tuple[float, ...], Field(strict=False)]


class RegionalCoordinationTrace(ScheduleValue):
    """Coordinator's latest accepted proposal, never a device measurement.

    Positive P/Q mean PCC import. Missing proposals remain None. Fresh means
    eligible for this barrier epoch, including an unexpired buffered response.
    Outage and local fallback are independent observations, not inferred from P.
    """

    region: str = Field(min_length=1)
    response_epoch: int | None = Field(ge=0)
    response_sent_tick: int | None = Field(ge=1)
    fresh: bool
    outage: bool
    fallback: bool
    proposal_p_mw: ReplayPowerSeries | None
    proposal_q_mvar: ReplayPowerSeries | None
    reference_p_mw: ReplayPowerSeries
    reference_q_mvar: ReplayPowerSeries

    @model_validator(mode="after")
    def aligned(self) -> "RegionalCoordinationTrace":
        count = len(self.reference_p_mw)
        if not count or len(self.reference_q_mvar) != count:
            raise ValueError("reference P/Q horizons must align")
        evidence = (
            self.response_epoch,
            self.response_sent_tick,
            self.proposal_p_mw,
            self.proposal_q_mvar,
        )
        if any(value is None for value in evidence):
            if not all(value is None for value in evidence) or self.fresh:
                raise ValueError(
                    "missing proposal must have no response provenance or freshness"
                )
        elif any(
            len(values) != count
            for values in (
                self.proposal_p_mw,
                self.proposal_q_mvar,
            )
            if values is not None
        ):
            raise ValueError("proposal and reference horizons must align")
        return self


class CoordinationIterationTrace(ScheduleValue):
    """Lightweight immutable replay evidence for one communication tick.

    Epoch identifies the barrier being collected. References are AFTER this
    tick's projection (unchanged if global_updated is false). Time is a separate
    planning axis in hours, never a conversion of communication_tick.
    """

    version: Literal["coordination-trace-v1"] = "coordination-trace-v1"
    communication_tick: int = Field(ge=1)
    coordination_epoch: int = Field(ge=0)
    global_updated: bool
    time_hours: tuple[float, ...] = Field(strict=False)
    regions: tuple[RegionalCoordinationTrace, ...] = Field(strict=False)

    @model_validator(mode="after")
    def aligned(self) -> "CoordinationIterationTrace":
        if (
            not self.time_hours
            or any(
                right <= left
                for left, right in zip(self.time_hours, self.time_hours[1:])
            )
            or self.time_hours[0] < 0
        ):
            raise ValueError(
                "planning time must be nonnegative and strictly increasing"
            )
        names = [region.region for region in self.regions]
        if not names or len(set(names)) != len(names):
            raise ValueError("trace requires unique region IDs")
        for region in self.regions:
            if len(region.reference_p_mw) != len(self.time_hours):
                raise ValueError("regional horizons must match planning time")
            if (
                region.response_sent_tick is not None
                and region.response_sent_tick > self.communication_tick
            ):
                raise ValueError("response cannot come from a future tick")
            if (
                region.response_epoch is not None
                and region.response_epoch > self.coordination_epoch
            ):
                raise ValueError("response cannot come from a future epoch")
            if region.fresh and region.response_epoch != self.coordination_epoch:
                raise ValueError("fresh response must belong to the collected epoch")
        if self.global_updated and not all(region.fresh for region in self.regions):
            raise ValueError("barrier update requires all fresh regions")
        return self


class ResourceTrajectory(ScheduleValue):
    resource_id: str = Field(min_length=1)
    bus_id: str = Field(min_length=1)
    resource_type: Literal["wind", "pv", "storage", "svg"]
    active_power_mw: tuple[float, ...]
    reactive_power_mvar: tuple[float, ...]

    @model_validator(mode="after")
    def aligned(self) -> "ResourceTrajectory":
        if not self.active_power_mw or len(self.active_power_mw) != len(
            self.reactive_power_mvar
        ):
            raise ValueError("resource P/Q trajectories must have equal nonzero length")
        return self


class AdoptedOrigin(ScheduleValue):
    interval_index: int = Field(ge=0)
    window_start_interval: int = Field(ge=0)
    window_end_interval: int = Field(gt=0)
    source_slot: Literal[0] = 0

    @model_validator(mode="after")
    def first_slot(self) -> "AdoptedOrigin":
        if (
            self.interval_index != self.window_start_interval
            or self.window_end_interval <= self.interval_index
        ):
            raise ValueError("adopted first slot must belong to its source window")
        return self


class AdoptedSchedule(ScheduleValue):
    """PCC import positive; resource injection positive; no global solve claim."""

    schema_version: Literal["adopted-schedule-v1"] = "adopted-schedule-v1"
    microgrid_id: str = Field(min_length=1)
    start: AwareDatetime
    step_minutes: int = Field(gt=0)
    p_grid_mw: tuple[float, ...]
    q_grid_mvar: tuple[float, ...]
    wind_available_mw: tuple[float, ...]
    resource_schedules: tuple[ResourceTrajectory, ...]
    origins: tuple[AdoptedOrigin, ...]
    scope: Literal["adopted_commands_not_measurements"] = (
        "adopted_commands_not_measurements"
    )
    optimality_status: Literal["not_assessed_for_adopted_horizon"] = (
        "not_assessed_for_adopted_horizon"
    )
    objective_cny: None = None
    objective_status: Literal["not_computed_for_adopted_horizon"] = (
        "not_computed_for_adopted_horizon"
    )

    @model_validator(mode="after")
    def aligned(self) -> "AdoptedSchedule":
        count = len(self.p_grid_mw)
        if not count or any(
            len(v) != count
            for v in (self.q_grid_mvar, self.wind_available_mw, self.origins)
        ):
            raise ValueError("adopted PCC/availability/provenance horizons must align")
        ids = [s.resource_id for s in self.resource_schedules]
        if (
            not ids
            or len(ids) != len(set(ids))
            or any(len(s.active_power_mw) != count for s in self.resource_schedules)
        ):
            raise ValueError("adopted resources must be unique and horizon aligned")
        indices = [s.interval_index for s in self.origins]
        if indices != list(range(indices[0], indices[0] + count)):
            raise ValueError("adopted intervals must be chronological and contiguous")
        return self


class FirstStepDecision(ScheduleValue):
    origin: AdoptedOrigin
    p_grid_mw: float
    q_grid_mvar: float
    wind_available_mw: float
    resources: tuple[ResourceTrajectory, ...]

    @model_validator(mode="after")
    def one_slot(self) -> "FirstStepDecision":
        ids = [s.resource_id for s in self.resources]
        if (
            not ids
            or len(ids) != len(set(ids))
            or any(len(s.active_power_mw) != 1 for s in self.resources)
        ):
            raise ValueError(
                "first-step decision requires one slot per unique resource"
            )
        return self


class LegacyAdoptedScheduleRecord(ScheduleValue):
    """Historical unversioned archive; certificates retain unverified scope.

    Read-only compatibility type, deliberately not accepted for execution.
    No invented timestamps, origins or full-horizon objective are added.
    """

    success: bool
    status: int
    message: str
    objective_cny: float
    solver_objective_without_constants_cny: float
    mip_gap: float | None
    microgrids: dict[str, dict[str, JsonValue]]
    cluster: dict[str, JsonValue]
    model_size: dict[str, int]


@dataclass
class ADMMIteration:
    iteration: int
    primal_residual: float
    dual_residual: float
    primal_tolerance: float
    dual_tolerance: float
    local_objective_cny: float
    fresh_region_count: int
    convergence_streak: int = 0
    fallback_regions: list[str] = field(default_factory=list[str])
    coordination: CoordinationIterationTrace | None = None
