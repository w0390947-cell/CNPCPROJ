"""网页与其他交互式客户端共用的纯仿真服务入口。

本模块不依赖 HTTP，也不写出图片。调用方提交经过校验的请求后，可获得
稳定、带单位、可直接 JSON 序列化的结果契约。现有数学模型仍由原模块实现。
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from math import hypot
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from .ac_consistency import solve_case_ac_consistent
from .ac_power_flow import validate_ac_dispatch
from .admm import run_admm_coordination
from .analysis import validate_result
from .bootstrap.adapters.cluster_execution import (
    ClusterFleetProfile, FleetClusterWindow, FleetLiveEvidence, capture_cluster_inputs, cluster_energy_history, execute_cluster_profiles,
    report_cluster_fleet, report_cluster_objectives, run_cluster_execution,
)
from .bootstrap.adapters.patent2_example import build_example, describe_example, finish_example
from .bootstrap.adapters.project_dataset import build_synthetic_case
from .bootstrap.adapters.single_execution import (
    FleetProfile,
    execute_fleet,
    describe_single_initial,
    packaged_single_profile,
    run_local_operation,
    local_execution_bill,
    archived_execution_bill,
    archived_local_network_assessment,
    archived_network_assessment,
    network_execution_stop,
    optimized_execution_bill,
    prepare_joint_reference,
    prepare_single_case,
    profile_load_events,
    run_single_execution,
    single_energy_history,
    single_execution_policy,
    verify_joint_reference,
)
from .data import MicrogridData, ProjectCase
from .hierarchy_types import ADMMConfig, CommunicationConfig
from .kernel.observability import ExecutionObserver
from .model import OptimizationResult, solve_case
from .modules.dispatch.api import (
    assess_reference_economics,
    build_coordination_calibration,
)
from .modules.dispatch.contracts import (
    ACCOUNTING_VERSION,
    MAX_SOLVE_BUDGET_SECONDS,
    ACRecoveryEvidence,
    ComputationQualityPolicy,
    ComputationQualityReport,
    CoordinationBudgetEvidence,
    CoordinationIterationTrace,
    CoordinationSnapshot,
    DispatchCapabilities,
    OptimizationQuality,
    ReferenceEconomics,
)
from .modules.power_flow.api import (
    DailyLineMeter, DailyPowerFactorAssessment, ExecutionNetworkMonitor, assess_cluster_import, certified_ac_loss_bounds,
    summarize_cluster_validation,
)
from .modules.power_flow.contracts import ClusterValidation, ExecutionNetworkAssessment, RegionalImport
from .modules.reporting.api import current_result_view
from .modules.studies.api import validate_scenario_events
from .modules.studies.contracts import (
    SecondInputPolicy,
    ClusterRunInputs, ClusterTimeSeriesPoint,
    SamplingStepSeconds,
    DisturbanceSettings,
    CommunicationEventExecution,
    Patent2Evidence,
    Patent2Scenario,
    PACKAGED_REGIONS,
    PackagedRegion,
    RegionId,
    ScenarioEventRecord,
)
from .network_model import validate_legacy_network_alignment
from .scenario_events import ScenarioEvent, apply_physical_events
from .workflows.cluster_execution.contracts import (
    ClusterExecution, ClusterObjectiveReport, ClusterSafetyStep, RegionalExecution, RollingProgress,
)
from .workflows.research_case.contracts import OperatingEvidence
from .workflows.single_execution.contracts import (
    ExecutionBill,
    FleetCheckpoint,
    SingleBoundaryRequest,
    SingleExecution,
    SingleInitialPreview,
    SingleResearchPolicy,
)

SCHEMA_VERSION = "4.0.0"
# Supported v2 archives are projected to the current contract before validation.
SINGLE_SCHEMA_VERSIONS = frozenset({SCHEMA_VERSION})
SIMULATED_DATA_NOTICE = "全部网络与运行数据均为参数化模拟数据，不代表实际油田数据。"


class ScenarioType(str, Enum):
    SINGLE_MICROGRID = "single_microgrid"
    CLUSTER_COORDINATION = "cluster_coordination"


RecordedScenarioType = ScenarioType | Literal["communication_fault"]


class SolverFormulation(str, Enum):
    MISOCP = "misocp"
    LEGACY_MILP = "legacy_milp"


class SimulationStage(str, Enum):
    PREPARING_CASE = "preparing_case"
    SOLVING_OPTIMIZED = "solving_optimized"
    VALIDATING = "validating"
    SERIALIZING = "serializing"
    SUCCEEDED = "succeeded"


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


SolveBudgetSeconds = Annotated[float, Field(strict=True, gt=0, le=MAX_SOLVE_BUDGET_SECONDS)]


class SolverOptions(ContractModel):
    formulation: SolverFormulation = SolverFormulation.MISOCP
    time_limit_seconds: float = Field(default=60.0, gt=0.0, le=MAX_SOLVE_BUDGET_SECONDS)
    quality_policy: Literal["quality-first-v1"] | None = None
    single_solve_seconds: tuple[SolveBudgetSeconds, SolveBudgetSeconds, SolveBudgetSeconds] | None = Field(
        default=None,
        description="Three strictly increasing time limits in seconds for single-microgrid optimization.",
        exclude_if=lambda value: value is None,
    )

    @field_validator("single_solve_seconds")
    @classmethod
    def validate_single_solve_seconds(cls, value: tuple[float, float, float] | None) -> tuple[float, float, float] | None:
        if value is not None:
            ComputationQualityPolicy(solve_seconds=value)
        return value

    def single_quality_policy(self) -> ComputationQualityPolicy:
        if self.single_solve_seconds is None:
            return ComputationQualityPolicy()
        return ComputationQualityPolicy(solve_seconds=self.single_solve_seconds)


class _SimulationRequestOptions(ContractModel):
    """Common options for executing a study or reading its archived inputs."""

    name: str = Field(default="单微网快速仿真", min_length=1, max_length=80)
    patent2_case: Patent2Scenario | None = None
    region: RegionId = "SC"
    sample_step_seconds: SamplingStepSeconds = 1
    disturbance: DisturbanceSettings | None = Field(default=None, exclude_if=lambda value: value is None)
    regional_plan_workers: int | None = Field(default=None, strict=True, ge=1, le=3, exclude_if=lambda value: value is None)
    steps: int = Field(default=8, ge=1, le=288)
    storage_enabled: bool = True
    solver: SolverOptions = Field(default_factory=SolverOptions)
    admm_max_iterations: int = Field(default=220, ge=4, le=1000)
    single_boundary: SingleBoundaryRequest | None = None
    single_research: SingleResearchPolicy | None = None


class SimulationRequestRecord(_SimulationRequestOptions):
    """Recorded inputs, including historical combinations no longer executable."""

    scenario_type: RecordedScenarioType = ScenarioType.SINGLE_MICROGRID
    communication_loss_probability: float | None = Field(default=None, ge=0.0, le=1.0, exclude_if=lambda value: value is None)
    communication_max_delay_iterations: int | None = Field(default=None, ge=0, le=20, exclude_if=lambda value: value is None)
    communication_outage_region: Literal["SC", "YA_B", "YA_C"] | None = Field(default=None, exclude_if=lambda value: value is None)
    communication_outage_start_iteration: int | None = Field(default=None, ge=1, le=1000, exclude_if=lambda value: value is None)
    communication_outage_end_iteration: int | None = Field(default=None, ge=1, le=1000, exclude_if=lambda value: value is None)
    events: list[ScenarioEventRecord] = Field(default_factory=list, max_length=20)

class ResearchSimulationRequest(_SimulationRequestOptions):
    """Executable request; validated separately from stored historical evidence."""

    scenario_type: ScenarioType = ScenarioType.SINGLE_MICROGRID
    events: list[ScenarioEvent] = Field(default_factory=list, max_length=20)
    cluster_event_regions: ClassVar[tuple[str, ...] | None] = None

    @model_validator(mode="before")
    @classmethod
    def read_legacy_defaults(cls, data: Any) -> Any:
        """Normal frozen runs used to serialize communication settings they did not use."""
        if not isinstance(data, dict):
            return data
        legacy_defaults = {
            "communication_loss_probability": (0.05, 0.0),
            "communication_max_delay_iterations": (2, 0),
            "communication_outage_region": ("YA_B",),
            "communication_outage_start_iteration": (12,),
            "communication_outage_end_iteration": (22,),
        }
        return {
            key: value for key, value in data.items()
            if value not in legacy_defaults.get(key, ())
        }

    def validate_joint_formulation(self) -> None:
        if self.steps < 4:
            raise ValueError("cluster scenarios require at least four time steps for joint planning")
        if self.solver.formulation is not SolverFormulation.MISOCP:
            raise ValueError("多设备联合规划使用 MISOCP，所选求解模型不适用")

    @model_validator(mode="after")
    def validate_scenario_options(self) -> "ResearchSimulationRequest":
        if self.solver.single_solve_seconds is not None and self.scenario_type is not ScenarioType.SINGLE_MICROGRID:
            raise ValueError("单微网分级预算仅适用于单微网优化")
        if self.patent2_case is not None and (
            self.scenario_type is not ScenarioType.CLUSTER_COORDINATION
            or self.steps != 4 or self.sample_step_seconds != 1 or not self.storage_enabled or self.events
            or self.admm_max_iterations != 1000 or self.solver.time_limit_seconds != 60
            or self.disturbance not in (None, DisturbanceSettings()) or self.regional_plan_workers not in (None, 3)
            or self.solver.quality_policy is not None
            or self.solver.formulation is not SolverFormulation.MISOCP
        ):
            raise ValueError("patent2 example requires the fixed 60-minute study and declared solver settings")
        if self.scenario_type is ScenarioType.SINGLE_MICROGRID and self.solver.formulation is not SolverFormulation.MISOCP:
            raise ValueError("single-microgrid execution requires the unified MISOCP algorithm")
        if self.regional_plan_workers is not None and self.scenario_type is ScenarioType.SINGLE_MICROGRID:
            raise ValueError("regional planning parallelism requires a cluster")
        if self.single_research is not None and self.scenario_type is not ScenarioType.SINGLE_MICROGRID:
            raise ValueError("single research assumptions require a single-microgrid scenario")
        if self.single_boundary is not None and (
            self.scenario_type is not ScenarioType.SINGLE_MICROGRID
            or self.solver.formulation is not SolverFormulation.MISOCP or self.events
        ):
            raise ValueError("single boundary requires single MISOCP with fixed topology and authority; events need a new certified domain")
        if self.solver.quality_policy is not None and (
            self.solver.formulation is not SolverFormulation.MISOCP
        ):
            raise ValueError("quality-first policy requires a MISOCP single or cluster scenario")
        validate_scenario_events(
            self.scenario_type.value, self.region, self.events,
            available_regions=(self.region,) if self.scenario_type is ScenarioType.SINGLE_MICROGRID else self.cluster_event_regions,
        )
        if self.cluster_event_regions is not None and self.scenario_type is ScenarioType.CLUSTER_COORDINATION and self.steps < 4:
            raise ValueError("cluster scenarios require at least four time steps")
        return self


class SimulationRequest(ResearchSimulationRequest):
    """Requests without a frozen research input select a packaged region."""

    region: PackagedRegion = "SC"
    cluster_event_regions = PACKAGED_REGIONS


class ProgressUpdate(ContractModel):
    stage: SimulationStage
    label: str
    sequence: int = Field(ge=1)
    total_stages: int = Field(default=6, ge=1)
    rolling: RollingProgress | None = None


class TopologyNode(ContractModel):
    id: str
    label: str
    kind: Literal["pcc", "main", "wind", "pv", "flex"]
    region: RegionId | None = None


class TopologyEdge(ContractModel):
    id: str
    source: str
    target: str
    resistance_pu: float
    reactance_pu: float
    capacity_mva: float
    branch_kind: Literal["line", "transformer"] = "line"
    tap_ratio: float = 1.0
    region: RegionId | None = None


class ValidationItem(ContractModel):
    code: str
    label: str
    passed: bool
    actual: bool | int | float | str | None = None
    limit: bool | int | float | str | None = None
    unit: str | None = None
    scope: str
    explanation: str
    validation_basis: Literal["centralized_reference", "admm_reference", "day_ahead", "intraday", "minute"] | None = None
    assessment_status: Literal["passed", "violated", "unknown", "not_computed", "not_applicable"] | None = None


class StorageEnergyEventResult(ContractModel):
    event_id: str
    region: str
    device_id: str
    device_name: str
    deadline_minute: int
    target_mwh: float
    tolerance_mwh: float
    actual_mwh: float | None
    status: Literal["met", "missed", "pending"]


class TimeSeriesPoint(ContractModel):
    time_hour: float
    price_cny_per_mwh: float
    load_mw: float
    load_mvar: float
    p_grid_optimized_mw: float
    q_grid_optimized_mvar: float
    power_factor: float
    wind_available_mw: float
    wind_used_mw: float
    wind_q_mvar: float | None = Field(
        default=None,
        description="Regional wind reactive plan in Mvar; positive injection, negative absorption; null for missing historical data.",
    )
    pv_available_mw: float
    pv_used_mw: float
    storage_charge_mw: float
    storage_discharge_mw: float
    storage_energy_mwh: float
    svg_q_mvar: float
    minimum_voltage_pu: float
    maximum_voltage_pu: float
    maximum_line_loading_pu: float
    active_loss_mw: float
    p_grid_security_floor_mw: float
    p_grid_security_headroom_mw: float


class ADMMHistoryPoint(ContractModel):
    iteration: int
    primal_residual: float
    dual_residual: float
    primal_tolerance: float
    dual_tolerance: float
    fresh_region_count: int
    convergence_streak: int
    fallback_regions: list[str]
    coordination: CoordinationIterationTrace | None = None


class CommunicationSummary(ContractModel):
    """Transport metrics and optional evidence from retired simulation archives."""

    sent: int
    delivered: int
    dropped: int
    delayed: int
    outage_dropped: int
    stale_uses: int
    fallback_uses: int
    loss_probability: float
    loss_start_iteration: int | None = None
    loss_end_iteration: int | None = None
    outage_region: str | None = None
    outage_start_iteration: int | None = None
    outage_end_iteration: int | None = None
    event_executions: tuple[CommunicationEventExecution, ...] = ()


class ResearchRunIdentity(ContractModel):
    simulation_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    case_id: str = Field(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")
    case_revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class SimulationMetadata(ContractModel):
    schema_version: str = SCHEMA_VERSION
    generated_at: str
    data_source: Literal["parameterized_simulation"] = "parameterized_simulation"
    data_notice: str = SIMULATED_DATA_NOTICE
    scenario_type: RecordedScenarioType
    region: str
    steps: int
    dt_hours: float
    formulation: SolverFormulation | Literal["local_operating_rules"]
    # Accepted from older results, omitted from current response serialization.
    dataset_id: str | None = Field(default=None, exclude=True)
    dataset_revision: str | None = Field(default=None, exclude=True)
    dataset_sha256: str | None = None
    profile_kind: str | None = None
    research_run: ResearchRunIdentity | None = Field(default=None, exclude_if=lambda value: value is None)


class ExecutiveSummary(ContractModel):
    overall_passed: bool
    assessment_status: Literal["not_applicable"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description="When not applicable, overall_passed is false and carries no verdict.",
    )
    headline: str
    optimized_economic_cost_cny: float | None
    reference_plan_cost_cny: float | None = Field(default=None, exclude_if=lambda value: value is None)
    optimized_peak_import_mw: float | None
    total_active_loss_mwh: float | None
    minimum_power_factor: float | None
    minimum_voltage_pu: float | None
    maximum_voltage_pu: float | None


class SimulationResult(ContractModel):
    cluster_objectives: ClusterObjectiveReport | None = Field(default=None, exclude_if=lambda value: value is None)
    execution_network: ExecutionNetworkAssessment | None = Field(default=None, exclude_if=lambda value: value is None)
    daily_power_factor: DailyPowerFactorAssessment | None = Field(default=None, exclude_if=lambda value: value is None)
    execution_bill: ExecutionBill | None = Field(default=None, exclude_if=lambda value: value is None)
    local_operation: OperatingEvidence | None = Field(default=None, exclude_if=lambda value: value is None)
    storage_energy_event_results: tuple[StorageEnergyEventResult, ...] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    patent2_evidence: Patent2Evidence | None = None
    cluster_inputs: ClusterRunInputs | None = None
    metadata: SimulationMetadata
    request: SimulationRequestRecord
    executive_summary: ExecutiveSummary
    topology_nodes: list[TopologyNode]
    topology_edges: list[TopologyEdge]
    validation_items: list[ValidationItem]
    comparison: dict[str, float]
    solver: dict[str, Any]
    timeseries: list[TimeSeriesPoint]
    cluster_timeseries: list[ClusterTimeSeriesPoint] = Field(default_factory=list)
    admm_history: list[ADMMHistoryPoint] = Field(default_factory=list)
    communication: CommunicationSummary | None = None
    # Missing on historical v1.0 results: never relabel old accounting as v2.
    economic_accounting_version: str | None = None
    reference_economics: ReferenceEconomics | None = None
    cluster_validation: ClusterValidation | None = None
    coordination_snapshot: CoordinationSnapshot | None = None
    cluster_execution: ClusterExecution | None = None
    single_execution: SingleExecution | None = None
    computation_quality: ComputationQualityReport | None = None


    @model_validator(mode="before")
    @classmethod
    def explicit_single_version(cls, value: Any) -> Any:
        if isinstance(value, dict):
            value = current_result_view(value, SCHEMA_VERSION)
            metadata = value.get("metadata")
            if isinstance(metadata, dict) and metadata.get("scenario_type") == "single_microgrid":
                if metadata.get("schema_version") not in SINGLE_SCHEMA_VERSIONS:
                    raise ValueError("historical single results require the archived environment")
        return value

    @model_validator(mode="after")
    def current_single_evidence(self) -> "SimulationResult":
        if self.execution_network is None and self.metadata.scenario_type == "single_microgrid":
            if self.local_operation and len(self.local_operation.regions) == 1:
                self.execution_network = archived_local_network_assessment(self.local_operation)
            elif self.single_execution:
                self.execution_network = archived_network_assessment(self.single_execution, self.request.sample_step_seconds)
        if self.local_operation and self.execution_bill is None and self.metadata.scenario_type == "single_microgrid":
            self.execution_bill = local_execution_bill(self.local_operation)
        elif self.single_execution and self.execution_bill is None and self.single_execution.completed_minutes:
            self.execution_bill = archived_execution_bill(self.single_execution)
        if self.execution_bill is not None or self.execution_network is not None:
            if self.single_execution:
                coverage = self.single_execution.completed_minutes, self.single_execution.total_minutes
            elif self.local_operation and len(self.local_operation.regions) == 1:
                coverage = len(next(iter(self.local_operation.regions.values()))), self.local_operation.requested_minutes
            else:
                raise ValueError("single execution evidence lacks a matching run")
            for record in (self.execution_bill, self.execution_network):
                if record is not None and (
                    self.metadata.scenario_type != "single_microgrid"
                    or coverage != (record.completed_minutes, record.requested_minutes)
                ):
                    raise ValueError("evidence coverage differs from the execution record")
            if self.execution_network and self.execution_network.sample_seconds != self.request.sample_step_seconds:
                raise ValueError("network observation sampling differs from the declared clock")
        if self.executive_summary.assessment_status == "not_applicable" and (
            self.local_operation is None or self.executive_summary.overall_passed or self.validation_items
        ):
            raise ValueError("unassessed results require local operating evidence and no validation verdict")
        if self.local_operation is not None:
            if (self.metadata.profile_kind != "local-pv-v1" or self.single_execution or self.cluster_execution
                    or self.local_operation.sample_seconds != self.request.sample_step_seconds
                    or self.local_operation.requested_minutes != self.request.steps * 15):
                raise ValueError("local operating evidence differs from the recorded execution mode or clock")
        execution = self.single_execution or self.cluster_execution
        if execution and execution.policy.second_inputs.step_seconds != self.request.sample_step_seconds:
            raise ValueError("execution sampling step differs from the recorded request")
        if execution and self.request.disturbance is not None:
            actual = execution.policy.second_inputs.model_dump(include=set(DisturbanceSettings.model_fields))
            if actual != self.request.disturbance.model_dump():
                raise ValueError("execution disturbance differs from the recorded request")
        if (self.cluster_execution and self.request.regional_plan_workers is not None
                and self.cluster_execution.algorithm_version != "fleet-joint-interval-v1"):
            if self.cluster_execution.policy.regional_plan_workers != self.request.regional_plan_workers:
                raise ValueError("regional planning parallelism differs from the recorded request")
        if self.metadata.scenario_type is ScenarioType.SINGLE_MICROGRID:
            if self.metadata.schema_version not in SINGLE_SCHEMA_VERSIONS or (self.single_execution is None and self.local_operation is None):
                raise ValueError("single results require current unified execution evidence; use the archive for historical results")
        return self


ProgressCallback = Callable[[ProgressUpdate], None]


def _emit(
    callback: ProgressCallback | None,
    stage: SimulationStage,
    label: str,
    sequence: int,
    *,
    rolling: RollingProgress | None = None,
    total_stages: int = 5,
) -> None:
    if callback is not None:
        callback(
            ProgressUpdate(stage=stage, label=label, sequence=sequence, rolling=rolling, total_stages=total_stages)
        )


def _solve(
    case: ProjectCase,
    names: list[str],
    *,
    formulation: SolverFormulation,
    storage_enabled: bool,
    time_limit_seconds: float,
    cluster_coordination: bool = False,
    quality_policy: ComputationQualityPolicy | None = None,
    trace: ExecutionObserver | None = None,
    source: str = "reference",
) -> tuple[OptimizationResult, dict[str, Any]]:
    if formulation is SolverFormulation.LEGACY_MILP:
        if trace is not None:
            trace.handoff(source, "milp", "model_inputs")
        with trace.span("milp") if trace is not None else nullcontext():
            result = solve_case(
                case,
                names,
                storage_enabled=storage_enabled,
                cluster_coordination=cluster_coordination,
                time_limit_seconds=time_limit_seconds,
                **({"trace": trace} if trace is not None else {}),
            )
        return result, {
            "ac_consistency_required": False,
            "security_floor_basis": "legacy_pcc_import_lower_bound",
            "reactive_loss_basis": "legacy_lindistflow_omits_series_reactive_losses",
        }

    checked = solve_case_ac_consistent(
        case,
        names,
        storage_enabled=storage_enabled,
        cluster_coordination=cluster_coordination,
        time_limit_seconds=time_limit_seconds,
        quality_policy=quality_policy,
        **({"trace": trace, "trace_source": source} if trace is not None else {}),
    )
    if not checked.passed:
        raise RuntimeError(
            f"AC consistency failed: {checked.stop_reason}; "
            f"quality evidence: {[q.model_dump() for q in checked.optimization_quality]}"
        )
    last = checked.history[(checked.selected_consistency_iteration or len(checked.history))-1]
    return checked.optimization, {
        "ac_consistency_required": True,
        "optimization_quality": [q.model_dump(mode="json") for q in checked.optimization_quality],
        "ac_recovery": checked.recovery.model_dump(mode="json") if checked.recovery else None,
        "ac_consistency_passed": checked.passed,
        "ac_consistency_stop_reason": checked.stop_reason,
        "ac_consistency_iterations": checked.iterations,
        "maximum_cone_relative_gap": float(last.cone_relative_gap),
        "maximum_line_p_loss_difference_mw": float(last.line_p_loss_difference_mw),
        "maximum_line_q_loss_difference_mvar": float(last.line_q_loss_difference_mvar),
        "maximum_voltage_difference_pu": float(last.voltage_difference_pu),
    }


def _reference_quality(
    policy: ComputationQualityPolicy | None,
    optimized_details: dict[str, Any],
    coordination: tuple[CoordinationBudgetEvidence, ...] = (),
) -> tuple[ComputationQualityReport | None, list[ValidationItem]]:
    """Project recorded solver evidence into the same quality gates for both views."""
    if policy is None:
        return None, []
    attempts = tuple(OptimizationQuality.model_validate(q) for q in optimized_details["optimization_quality"])
    recovery_evidence = optimized_details.get("ac_recovery")
    recovery = ACRecoveryEvidence.model_validate(recovery_evidence) if recovery_evidence is not None else None
    report = ComputationQualityReport(
        policy=policy,
        reference_optimizations={"optimized": attempts},
        reference_coordination=coordination,
        reference_ac_recovery={"optimized": recovery} if recovery is not None else {},
    )
    if not attempts:
        return report, []
    if recovery is not None:
        selected = recovery.attempts[recovery.selected_attempt - 1] if recovery.selected_attempt else None
        proven = recovery.original_optimality == "proven"
        check = ValidationItem(
            code="REFERENCE_OPTIMIZATION_QUALITY", label="参考优化最优性精度",
            passed=proven, scope="optimized",
            actual=selected.relative_gap if selected and selected.phase == "original_objective" else None,
            limit=policy.relative_gap,
            explanation="原目标精度已证明" if proven else "可行恢复计划；原经济目标最优性未证明",
            validation_basis="centralized_reference",
            assessment_status="passed" if proven else "unknown",
        )
        return report, [check]
    quality = attempts[-1]
    return report, [ValidationItem(
        code="REFERENCE_OPTIMIZATION_QUALITY", label="参考优化最优性精度",
        passed=quality.status == "satisfied", scope="optimized",
        actual=quality.attempts[quality.selected_attempt - 1].relative_gap,
        limit=quality.target_relative_gap, explanation=quality.status,
        validation_basis="centralized_reference",
        assessment_status="passed" if quality.status == "satisfied" else "unknown",
    )]


def _require_success(label: str, result: OptimizationResult) -> None:
    if not result.success:
        raise RuntimeError(
            f"{label} failed: status={result.status}, message={result.message}"
        )


def _node_kind(bus: str, microgrid: MicrogridData) -> Literal["pcc", "main", "wind", "pv", "flex"]:
    if bus == microgrid.pcc_bus:
        return "pcc"
    if bus in microgrid.wind_capacity_mw:
        return "wind"
    if bus in microgrid.pv_capacity_mw:
        return "pv"
    if bus in {microgrid.storage.bus, microgrid.svg_bus}:
        return "flex"
    return "main"


def _topology(
    microgrid: MicrogridData, *, region: RegionId | None = None
) -> tuple[list[TopologyNode], list[TopologyEdge]]:
    lines = validate_legacy_network_alignment(microgrid).branches
    nodes = [
        TopologyNode(
            id=bus, label=bus.rsplit("_", 1)[-1],
            kind=_node_kind(bus, microgrid), region=region,
        )
        for bus in microgrid.buses
    ]
    edges = [
        TopologyEdge(
            id=line.name,
            source=line.parent,
            target=line.child,
            resistance_pu=line.r_pu,
            reactance_pu=line.x_pu,
            capacity_mva=line.s_max_mva,
            branch_kind=line.kind.value,
            tap_ratio=line.tap_ratio,
            region=region,
        )
        for line in lines
    ]
    return nodes, edges


def _validation_items(
    region: str,
    validation: dict[str, Any],
    ac_validation: dict[str, Any],
    pf_min: float,
) -> list[ValidationItem]:
    local = validation["microgrids"][region]
    ac_local = ac_validation["microgrids"][region]
    specifications = [
        ("NO_REVERSE_FLOW", "PCC 防倒送", "no_reverse", "PCC 受电功率满足防倒送约束"),
        ("PLANNING_SECURITY", "计划安全下界", "planning_security_floor_compliant", "PCC 计划满足时变安全下界"),
        ("POWER_FACTOR", "功率因数", "pf_compliant", f"{region} 区域 PCC 功率因数下限为 {pf_min}"),
        ("VOLTAGE", "节点电压", "voltage_compliant", "所有节点电压处于允许范围"),
        ("LINE_CAPACITY", "线路容量", "line_capacity_compliant", "所有线路负载率不超过容量"),
        ("STORAGE_MODE", "储能充放电互斥", "storage_not_simultaneous", "储能未同时充电和放电"),
        ("STORAGE_ENERGY", "储能能量边界", "storage_energy_compliant", "储能能量处于允许范围"),
    ]
    items = [
        ValidationItem(
            code=code,
            label=label,
            passed=bool(local[key]),
            actual=bool(local[key]),
            limit=True,
            scope=region,
            explanation=explanation,
        )
        for code, label, key, explanation in specifications
    ]
    items.append(ValidationItem(
        code="INDEPENDENT_AC",
        label="独立 AC 潮流复核",
        passed=bool(ac_local["passed"]),
        actual=bool(ac_local["passed"]),
        limit=True,
        scope=region,
        explanation="独立 AC 潮流收敛且电压、线路、功率因数和倒送复核通过",
    ))
    return items


def _timeseries(
    case: ProjectCase,
    microgrid: MicrogridData,
    optimized: OptimizationResult,
) -> list[TimeSeriesPoint]:
    opt = optimized.microgrids[microgrid.name]
    voltage = np.asarray(opt["voltage_pu"], dtype=float)
    loading = np.asarray(opt["line_loading_pu"], dtype=float)
    load_p = np.sum(np.vstack(list(microgrid.load_p_mw.values())), axis=0)
    load_q = np.sum(np.vstack(list(microgrid.load_q_mvar.values())), axis=0)
    energy = np.asarray(opt["storage_energy_mwh"], dtype=float)
    floor = np.asarray(opt["p_grid_security_floor_mw"], dtype=float)
    headroom = np.asarray(opt["p_grid_security_headroom_mw"], dtype=float)

    points: list[TimeSeriesPoint] = []
    for index, hour in enumerate(case.time_hours):
        points.append(TimeSeriesPoint(
            time_hour=float(hour),
            price_cny_per_mwh=float(case.price_cny_per_mwh[index]),
            load_mw=float(load_p[index]),
            load_mvar=float(load_q[index]),
            p_grid_optimized_mw=float(opt["p_grid_mw"][index]),
            q_grid_optimized_mvar=float(opt["q_grid_mvar"][index]),
            power_factor=float(opt["power_factor"][index]),
            wind_available_mw=float(opt["wind_available_mw"][index]),
            wind_used_mw=float(opt["wind_used_mw"][index]),
            wind_q_mvar=float(opt["wind_q_mvar"][index]),
            pv_available_mw=float(opt["pv_available_mw"][index]),
            pv_used_mw=float(opt["pv_used_mw"][index]),
            storage_charge_mw=float(opt["storage_charge_mw"][index]),
            storage_discharge_mw=float(opt["storage_discharge_mw"][index]),
            storage_energy_mwh=float(energy[index + 1]),
            svg_q_mvar=float(opt["svg_q_mvar"][index]),
            minimum_voltage_pu=float(np.min(voltage[:, index])),
            maximum_voltage_pu=float(np.max(voltage[:, index])),
            maximum_line_loading_pu=float(np.max(loading[:, index])),
            active_loss_mw=float(opt["loss_mw"][index]),
            p_grid_security_floor_mw=float(floor[index]),
            p_grid_security_headroom_mw=float(headroom[index]),
        ))
    return points


def preview_single_initial(
    request: ResearchSimulationRequest, case: ProjectCase,
) -> SingleInitialPreview:
    """Evaluate the fixed startup state without preparing or dispatching a job."""
    validate_scenario_events(
        request.scenario_type.value, request.region, request.events,
        available_regions=[mg.name for mg in case.microgrids],
    )
    return describe_single_initial(
        apply_physical_events(case, request.events), request.region,
        storage_enabled=request.storage_enabled, events=request.events,
        policy=single_execution_policy(
            request.solver.single_quality_policy()
            if request.solver.quality_policy or request.solver.single_solve_seconds is not None else None,
            sample_step_seconds=request.sample_step_seconds, disturbance=request.disturbance,
        ),
        boundary=request.single_boundary, research=request.single_research,
    )


def _run_single_microgrid(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None = None,
    *, input_case: ProjectCase | None = None, live_callback: Callable[[dict[str, JsonValue]], None] | None = None,
    trace: ExecutionObserver | None = None,
) -> SimulationResult:
    """运行单微网优化、校核和分钟执行。"""
    quality_policy = (
        request.solver.single_quality_policy()
        if request.solver.quality_policy or request.solver.single_solve_seconds is not None else None
    )
    _emit(progress_callback, SimulationStage.PREPARING_CASE, "构造参数化模拟算例", 1)
    case = apply_physical_events(
        input_case if input_case is not None else build_synthetic_case(steps=request.steps),
        request.events,
    )
    lookup = {microgrid.name: microgrid for microgrid in case.microgrids}
    microgrid = lookup[request.region]
    names = [request.region]

    execution_policy = single_execution_policy(quality_policy, sample_step_seconds=request.sample_step_seconds, disturbance=request.disturbance)
    prepare_reference = (
        prepare_single_case
        if request.solver.formulation is SolverFormulation.LEGACY_MILP
        else prepare_joint_reference
    )
    optimized_case = prepare_reference(
        case, request.region, storage_enabled=request.storage_enabled, policy=execution_policy,
    )

    from .bootstrap.adapters.single_provenance import capture_single_inputs
    input_capture = capture_single_inputs(case, execution_policy, {
        "request": request.model_dump(mode="json"),
        "packaged_inputs": input_case is None,
        "optimized_planning_case": optimized_case,
    })

    _emit(progress_callback, SimulationStage.SOLVING_OPTIMIZED, "求解单微网优化方案", 2)
    if trace is not None:
        trace.handoff("inputs", "reference", "case_inputs")
    optimized, optimized_details = _solve(
        optimized_case,
        names,
        formulation=request.solver.formulation,
        storage_enabled=request.storage_enabled,
        time_limit_seconds=request.solver.time_limit_seconds,
        quality_policy=quality_policy,
        **({"trace": trace} if trace is not None else {}),
    )
    _require_success("single optimized", optimized)
    optimized_details.update(verify_joint_reference(optimized_case, optimized, request.region))

    _emit(progress_callback, SimulationStage.VALIDATING, "执行约束与独立 AC 校核", 3)
    validation = validate_result(case, optimized, names)
    if trace is not None:
        trace.handoff("reference", "ac_check", "candidate_plan")
    with trace.span("ac_check") if trace is not None else nullcontext():
        ac_validation = validate_ac_dispatch(case, optimized, names)
    items = _validation_items(request.region, validation, ac_validation, case.assumptions.pf_min)
    comparison = {
        "optimized_peak_import_mw": float(optimized.cluster["peak_import_mw"]),
    }
    quality_report, quality_checks = _reference_quality(quality_policy, optimized_details)
    items.extend(quality_checks)
    if all(c.passed for c in quality_checks):
        if trace is not None:
            trace.handoff("reference", "execution", "reference_plan")
        execution = run_single_execution(
            case, optimized, request.region,
            input_capture=input_capture,
            storage_enabled=request.storage_enabled,
            time_limit_seconds=request.solver.time_limit_seconds,
            packaged_inputs=input_case is None, events=request.events,
            policy=execution_policy,
            boundary=request.single_boundary,
            research=request.single_research,
            **({"live": live_callback} if live_callback is not None else {}),
            **({"trace": trace} if trace is not None else {}),
            progress=lambda observation: _emit(
                progress_callback, SimulationStage.VALIDATING,
                "独立单微电网：动态规划、连续执行与实际状态反馈", 3,
                rolling=observation,
            ),
        )
    else:
        execution = SingleExecution(
            version="single-execution-v9",
            region=request.region, status="not_computed",
            reason="参考规划质量未通过，未采用为执行初始条件",
            storage_enabled=request.storage_enabled, policy=execution_policy,
            input_record=input_capture.record,
            total_minutes=round(len(case.time_hours) * case.assumptions.dt_hours * 60),
        )
    items.append(ValidationItem(
        code="SINGLE_UNIFIED_EXECUTION", label="独立单微电网统一规划与执行闭环",
        passed=execution.status == "passed", assessment_status=execution.status,
        scope=request.region, validation_basis="minute",
        actual=execution.completed_minutes, limit=execution.total_minutes, unit="min",
        explanation=execution.reason or (
            "统一经济优化、安全监督、备用续接与反馈执行；安全证书覆盖声明模型和扰动边界，跟踪结论按周期末证据单独判定；启动前过渡未评估"
            if execution.unified is not None else
            "参考规划质量未通过，未启动统一执行"
        ),
    ))
    if execution.unified is not None:
        proof = execution.unified
        items.extend((
            ValidationItem(code="SINGLE_HARD_TASK", label="硬任务可行续接与期限完成",
                passed=proof.hard_task.guarantee in ("maintained", "not_required") and proof.hard_task.outcome in ("met", "not_required"),
                assessment_status="passed" if proof.hard_task.guarantee in ("maintained", "not_required") and proof.hard_task.outcome in ("met", "not_required") else "violated" if proof.hard_task.outcome == "missed" else "unknown",
                scope=request.region, validation_basis="minute",
                explanation=proof.hard_task.reason or "原始储能任务区间与绝对期限保持不变；每次接纳策略均保留完成硬任务的安全续接。保证状态与实际期限结果分别记录。"),
            ValidationItem(code="SINGLE_TARGET_ACCEPTANCE",label="目标接受与有限区间跟踪证书",
                passed=proof.target_admission_status == "passed",
                assessment_status="passed" if proof.target_admission_status == "passed" else "violated"
                if proof.target_admission_status == "rejected" else "unknown" if proof.target_admissions else "not_computed",
                scope=request.region,validation_basis="minute",
                actual=sum(a.accepted for a in proof.target_admissions),limit=len(range(0, proof.requested_steps, proof.update_steps)),unit="target",
                explanation="内部目标下发前检查可达性、包络内反馈跟踪及安全续接；外部目标不改写。拒绝目标单独保留，不能计为通过。"),
            ValidationItem(code="SINGLE_SAFETY_CONTINUATION", label="条件安全与备用续接",
                passed=proof.status == "passed", assessment_status="passed" if proof.status == "passed" else "violated" if proof.status == "assumption_violated" else "unknown",
                scope=request.region, validation_basis="minute", actual=len(proof.steps), limit=proof.requested_steps, unit="min",
                explanation=proof.reason or "在预测边界、固定权限及声明响应模型内，对实际执行命令和可续接尾部逐一校核。"),
            ValidationItem(code="SINGLE_CYCLE_TRACKING", label="响应期限后的周期末 PCC 跟踪",
                passed=proof.tracking_status == "passed", assessment_status="passed" if proof.tracking_status == "passed" else "violated" if proof.tracking_status == "violated" else "not_computed",
                scope=request.region, validation_basis="minute",
                explanation="按请求目标和保留的响应期限判定；安全备用动作不自动获得跟踪通过结论。"),
        ))
    overall_passed = bool(validation["passed"] and ac_validation["passed"] and all(item.passed for item in items))

    _emit(progress_callback, SimulationStage.SERIALIZING, "整理网页结构化结果", 4)
    nodes, edges = _topology(microgrid)
    points = _timeseries(case, microgrid, optimized)
    local = validation["microgrids"][request.region]
    monitor = None
    if execution.unified is not None:
        monitor = ExecutionNetworkMonitor(
            execution.unified.domain.network, tuple(edge.id for edge in edges),
            sample_seconds=request.sample_step_seconds, power_factor_warning=case.assumptions.pf_min,
        )
    bill = optimized_execution_bill(
        execution, tuple(float(p) for p in case.price_cny_per_mwh),
        round(case.assumptions.dt_hours * 60), case.assumptions.storage_degradation_cny_per_mwh,
        network_monitor=monitor,
    )
    safety = monitor.result(
        execution.total_minutes, execution.completed_minutes,
        network_execution_stop(execution, "execution"),
        certification_performed=bool(execution.unified.steps),
    ) if monitor is not None and execution.unified is not None else None
    result = SimulationResult(
        computation_quality=quality_report,
        single_execution=execution,
        execution_bill=bill,
        execution_network=safety,
        economic_accounting_version=ACCOUNTING_VERSION,
        metadata=SimulationMetadata(
            dataset_sha256=case.dataset_sha256,
            profile_kind=case.profile_kind,
            generated_at=datetime.now(timezone.utc).isoformat(),
            scenario_type=request.scenario_type,
            region=request.region,
            steps=request.steps,
            dt_hours=case.assumptions.dt_hours,
            formulation=request.solver.formulation,
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        executive_summary=ExecutiveSummary(
            overall_passed=overall_passed,
            headline="单微电网动态规划与执行闭环校核通过"
            if overall_passed
            else "单微电网存在未通过的校核项",
            optimized_economic_cost_cny=None, reference_plan_cost_cny=float(optimized.cluster["economic_cost_cny"]),
            optimized_peak_import_mw=float(optimized.cluster["peak_import_mw"]),
            total_active_loss_mwh=float(optimized.cluster["total_active_loss_mwh"]),
            minimum_power_factor=float(local["minimum_power_factor"]),
            minimum_voltage_pu=float(local["minimum_voltage_pu"]),
            maximum_voltage_pu=float(local["maximum_voltage_pu"]),
        ),
        topology_nodes=nodes,
        topology_edges=edges,
        validation_items=items,
        comparison=comparison,
        solver={
            "success": optimized.success,
            "status": optimized.status,
            "message": optimized.message,
            "mip_gap": optimized.mip_gap,
            "model_size": optimized.model_size,
            "planning_model_version": optimized_details.get("planning_model_version"),
            "optimized": optimized_details,
        },
        timeseries=points,
    )
    _emit(progress_callback, SimulationStage.SUCCEEDED, "仿真与校核完成", 5)
    return result


def _interval_solver_evidence(plan: RegionalExecution, version: str) -> dict[str, Any]:
    evidence: dict[str, Any] = {
        "status": plan.solver_stop_reason,
        "relative_gap": plan.solver_relative_gap,
        "model_objective_cny": plan.solver_objective_cny,
        "model_lower_bound_cny": plan.solver_lower_bound_cny,
        "planning_model_version": version,
    }
    attempts = [check.model_dump(mode="json") for check in plan.checks if check.code == "PF_REPLAN"]
    if attempts:
        evidence["pf_recovery"] = attempts
    evidence["optimality_scope"] = "tightened_planning_model" if attempts else "forecast_reserve_planning_model"
    evidence["forecast_checks"] = [c.model_dump(mode="json") for c in plan.checks
                                   if c.code in {"FORECAST_REPLAN", "FORECAST_AC", "NOMINAL_PATH_AC"}]
    return evidence


def _fleet_unassessed_result(
    request: ResearchSimulationRequest, revision: str, step_minutes: int,
    execution: SingleExecution | ClusterExecution, reason: str,
    *, unproven_plan: str = "", ac_assessed: bool = True,
) -> SimulationResult:
    single = isinstance(execution, SingleExecution)
    if isinstance(execution, SingleExecution):
        assessment = execution.initial_network.startup if execution.initial_network else None
        certified = assessment is not None and assessment.certified
    else:
        certified = execution.safety is not None and all(
            r.startup is not None and r.startup.certified for r in execution.safety.domain.regions
        )
    headline = "初态校核通过，后续执行条件未获确认" if certified else "第 0 分钟未通过启动校核"
    scope = "single" if single else "cluster"
    checks = [ValidationItem(code="FLEET_STARTUP", label="初始状态与启动校核", passed=certified,
                             scope=scope, assessment_status="passed" if certified else "unknown",
                             explanation="初始状态通过独立交流校核。" if certified else reason)]
    solver: dict[str, Any] = {"status": "not_started"}
    if unproven_plan:
        headline = f"{unproven_plan}未取得通过校核的方案"
        if not ac_assessed:
            checks.append(ValidationItem(code="REFERENCE_PLAN", label=f"{unproven_plan}求解", passed=False,
                                         scope=scope, validation_basis="centralized_reference",
                                         assessment_status="unknown", explanation=reason))
        checks.append(ValidationItem(code="AC_NETWORK" if single else "JOINT_FORECAST_AC",
                                     label=f"{unproven_plan}独立 AC 校核", passed=False, scope=scope,
                                     validation_basis="centralized_reference", assessment_status="unknown" if ac_assessed else "not_computed",
                                     explanation=reason if ac_assessed else "求解未取得候选计划，未执行独立 AC 校核。"))
        solver = {"success": False, "status": "unknown", "message": reason}
    elif certified:
        checks.append(ValidationItem(code="FLEET_EXECUTION", label="执行条件校核", passed=False,
                                     scope=scope, assessment_status="unknown", explanation=reason))
    return SimulationResult(
        metadata=SimulationMetadata(
            generated_at=datetime.now(timezone.utc).isoformat(), scenario_type=request.scenario_type,
            region=request.region, steps=request.steps, dt_hours=step_minutes / 60, formulation=request.solver.formulation,
            dataset_sha256=revision, profile_kind="frozen_inventory_profile" if single else "fleet_joint_interval",
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        executive_summary=ExecutiveSummary(
            overall_passed=False, headline=headline,
            optimized_economic_cost_cny=None, optimized_peak_import_mw=None, total_active_loss_mwh=None,
            minimum_power_factor=None, minimum_voltage_pu=None, maximum_voltage_pu=None,
        ),
        single_execution=execution if single else None, cluster_execution=None if single else execution,
        topology_nodes=[], topology_edges=[], timeseries=[], comparison={}, solver=solver, validation_items=checks,
    )


def _run_fleet_microgrid(
    request: ResearchSimulationRequest,
    case: FleetProfile,
    progress_callback: ProgressCallback | None,
    live_callback: Callable[[dict[str, JsonValue]], None] | None,
    trace: ExecutionObserver | None,
) -> SimulationResult:
    quality_policy = request.solver.single_quality_policy()
    submitted_case = case
    study = profile_load_events(case.study, request.region, request.events)
    case = replace(case, study=study)
    if request.scenario_type is not ScenarioType.SINGLE_MICROGRID or request.steps != study.periods:
        raise ValueError("fleet profile requires its declared single-grid clock")
    step = study.step_minutes
    total = step * study.periods
    stages = {
        SimulationStage.PREPARING_CASE: (1, "装配已冻结的单微网输入"),
        SimulationStage.SOLVING_OPTIMIZED: (2, "求解多设备参考计划"),
        SimulationStage.VALIDATING: (3, "潮流校核与分钟闭环执行"),
        SimulationStage.SERIALIZING: (4, "整理仿真证据"),
        SimulationStage.SUCCEEDED: (5, "仿真与校核完成"),
    }

    def stage(code: str) -> None:
        state = SimulationStage(code)
        sequence, label = stages[state]
        _emit(progress_callback, state, label, sequence)

    def progress(minute: int) -> None:
        if minute % step == 0:
            _emit(progress_callback, SimulationStage.VALIDATING, "分钟闭环及实际设备状态反馈", 3, rolling=RollingProgress(
                current_window=minute // step, completed_windows=minute // step,
                total_windows=study.periods, start_minute=minute - step, end_minute=minute,
                total_minutes=total, phase="completed",
            ))

    fleet = execute_fleet(
        case, region=request.region, storage_enabled=request.storage_enabled,
        time_limit=quality_policy.solve_seconds[0], sample_step_seconds=request.sample_step_seconds,
        stage=stage, progress=progress, live=live_callback, trace=trace, disturbance=request.disturbance,
        quality_policy=quality_policy, request_snapshot=request.model_dump(mode="json"),
    )
    quality_report, quality_checks = _reference_quality(
        quality_policy,
        {"optimization_quality": fleet.reference_quality.get("optimized", ())},
    )
    assert quality_report is not None
    quality_report = quality_report.model_copy(update={"rolling_optimizations": fleet.rolling_quality})
    execution = fleet.execution
    proof = execution.unified
    assert proof is not None
    meter = (
        DailyLineMeter(study.daily_power_factor_lines, proof.domain.network, fleet.network.branch_ids, study.start, total)
        if study.daily_power_factor_lines else None
    )
    monitor = ExecutionNetworkMonitor(
        proof.domain.network, fleet.network.branch_ids, sample_seconds=request.sample_step_seconds,
        power_factor_warning=0.9 if meter else study.min_power_factor,
    )
    bill = optimized_execution_bill(execution, study.purchase_price, step, study.storage_throughput_cny_per_mwh,
                                   submitted_case.billing_inputs(execution.policy.second_inputs, request.events),
                                   line_meter=meter, network_monitor=monitor)
    daily_pf = meter.result() if meter is not None else None
    startup = execution.initial_network.startup if execution.initial_network else None
    initial_stage = (
        "execution" if fleet.reference is not None else "reference" if startup and startup.certified else "startup"
    )
    safety = monitor.result(
        total, execution.completed_minutes,
        network_execution_stop(execution, initial_stage),
        certification_performed=bool(proof.steps),
    )
    if fleet.reference is None:
        result = _fleet_unassessed_result(request, case.revision, step, execution, proof.reason,
                                          unproven_plan="参考计划" if startup and startup.certified else "",
                                          ac_assessed=fleet.reference_ac_assessed)
        return result.model_copy(update={
            "execution_bill": bill,
            "execution_network": safety,
            "daily_power_factor": daily_pf,
            "computation_quality": quality_report,
            "validation_items": [*result.validation_items, *quality_checks],
        })
    plan, reference_witness = fleet.reference.result, fleet.reference.pq_witness
    assert reference_witness is not None
    domain = proof.domain
    name_by_bus = {n.id: n.name for n in case.region.nodes}
    nodes = [TopologyNode(
        id=bus, label=name_by_bus[bus],
        kind="pcc" if i == domain.network.slack else "main", region=request.region,
    ) for i, bus in enumerate(fleet.network.bus_ids)]
    edges = [TopologyEdge(
        id=key, source=domain.network.buses[b.parent], target=domain.network.buses[b.child],
        resistance_pu=b.r_pu, reactance_pu=b.x_pu, capacity_mva=b.rating_mva, tap_ratio=b.tap,
        branch_kind="transformer" if kind == "transformer" else "line", region=request.region,
    ) for key, kind, b in zip(fleet.network.branch_ids, fleet.network.branch_kinds, domain.network.branches, strict=True)]
    points = []
    rows = {
        kind: tuple(r.resource_id for r in domain.devices.resources if r.kind == kind)
        for kind in ("wind", "pv", "storage", "svg")
    }
    start_hour = study.start.hour + study.start.minute / 60 + study.start.second / 3600
    forecast_check = next(c for c in plan.checks if c.code == "FORECAST_AC")
    for t, certificates in enumerate(fleet.reference_network):
        p, q = plan.p_mw[t], plan.q_mvar[t]
        lo = min(v.low for c in certificates for v in c.voltage_bounds)
        hi = max(v.high for c in certificates for v in c.voltage_bounds)
        rating = max((x / b.rating_mva for c in certificates
                      for x, b in zip(c.branch_mva_upper, domain.network.branches, strict=True)), default=0.0)
        loss_bounds = (certified_ac_loss_bounds(domain.network, c)[0] for c in certificates)
        mean_loss = sum((bound.low + bound.high) / 2 for bound in loss_bounds) / len(certificates)
        storage = [plan.resource_p_mw[key][t] for key in rows["storage"]]
        points.append(TimeSeriesPoint(
            time_hour=start_hour + t * step / 60, price_cny_per_mwh=study.purchase_price[t],
            load_mw=sum(study.p_load_mw[t]), load_mvar=sum(study.q_load_mvar[t]),
            p_grid_optimized_mw=p, q_grid_optimized_mvar=q,
            power_factor=p / hypot(p, q) if hypot(p, q) else 1.0,
            wind_available_mw=sum(d.available_mw[t] for d in study.wind),
            wind_used_mw=sum(plan.resource_p_mw[key][t] for key in rows["wind"]),
            wind_q_mvar=sum(plan.resource_q_mvar[key][t] for key in rows["wind"]),
            pv_available_mw=sum(d.available_mw[t] for d in study.pv),
            pv_used_mw=sum(plan.resource_p_mw[key][t] for key in rows["pv"]),
            storage_charge_mw=sum(-v for v in storage if v < 0),
            storage_discharge_mw=sum(v for v in storage if v > 0),
            storage_energy_mwh=sum(row[t + 1] for row in (plan.storage_energy_by_id_mwh or {}).values()),
            svg_q_mvar=sum(plan.resource_q_mvar[key][t] for key in rows["svg"]),
            minimum_voltage_pu=lo, maximum_voltage_pu=hi, maximum_line_loading_pu=rating,
            active_loss_mw=mean_loss,
            p_grid_security_floor_mw=domain.network.pcc_min_mw, p_grid_security_headroom_mw=p - domain.network.pcc_min_mw,
        ))
    assert plan.economic_cost_cny is not None
    reference_cost = plan.economic_cost_cny
    terminal = execution.last_completed_state
    assert isinstance(terminal, FleetCheckpoint)
    differences = {
        key: abs(terminal.storage_energy_by_id_mwh[key] - target)
        for key, target in (execution.storage_terminal_targets_mwh or {}).items()
    }
    def validation(code: str, label: str, passed: bool, text: str, *,
                   basis: Literal["centralized_reference", "minute"] = "minute", actual=None, limit=None,
                   missing: Literal["not_computed", "unknown", "violated", "not_applicable"] = "violated") -> ValidationItem:
        return ValidationItem(code=code, label=label, passed=passed, scope=request.region, explanation=text,
            validation_basis=basis, assessment_status="passed" if passed else missing, actual=actual, limit=limit)
    admitted_at = {a.start_step for a in proof.target_admissions}
    automatic_windows = sorted(proof.expected_automatic_windows)
    missing_windows = [k for k, _ in automatic_windows if k not in admitted_at]
    admission_detail = "各次滚动计划的接纳及备用缘由见仿真过程。"
    scope = proof.domain.storage_plan_scope
    missing_external = bool(missing_windows and scope and scope.external_pcc_target is not None)
    if missing_windows:
        admission_detail = "第 " + "、".join(map(str, missing_windows)) + (
            " 分钟的外部 PCC 目标未获接纳证书。" if missing_external else " 分钟缺少目标接纳记录。"
        )
    elif proof.target_admission_status == "not_applicable":
        admission_detail = "本次没有需要接纳固定 PCC 目标的窗口。"
    elif not automatic_windows:
        admission_detail = "设备指令占用控制时段，剩余连续自动时段不足以建立 PCC 跟踪承诺。"
    items = [
        validation("AC_NETWORK", "参考计划独立 AC 校核",
                   sum(map(len, fleet.reference_network)) == total and all(c.certified for row in fleet.reference_network for c in row),
                   forecast_check.reason + "按各母线预测范围复核固定设备出力，同时校核受电、电压和支路容量。",
                   basis="centralized_reference", actual=forecast_check.actual, limit=forecast_check.limit),
        validation("SINGLE_UNIFIED_EXECUTION", "单微网分钟闭环", execution.status == "passed", "独立设备状态反馈与安全、跟踪及期末校核。", actual=len(proof.steps), limit=total,
                   missing="violated" if execution.status == "violated" else "unknown" if proof.steps else "not_computed"),
        validation("SINGLE_SAFETY_CONTINUATION", "条件安全与备用续接", proof.status == "passed", proof.reason or "按已声明网络、设备和外部输入认证。", actual=len(proof.steps), limit=total,
                   missing="violated" if proof.status == "assumption_violated" else "unknown"),
        validation("SINGLE_TARGET_ACCEPTANCE", "目标接纳", proof.target_admission_status == "passed", admission_detail, actual=sum(x.accepted for x in proof.target_admissions), limit=len(automatic_windows),
                   missing="not_applicable" if proof.target_admission_status == "not_applicable" else
                           "violated" if proof.target_admission_status == "rejected" else
                           "unknown" if proof.target_admissions or missing_windows else "not_computed"),
        validation("SINGLE_CYCLE_TRACKING", "周期末 PCC 跟踪", proof.tracking_status == "passed",
                   "本次没有需要跟踪的固定 PCC 目标。" if proof.tracking_status == "not_applicable" else
                   "按已接纳的目标、响应期限与功率误差带校核。" if proof.domain.records_tracking_commitments else
                   "按已声明的目标、期限与功率误差带校核。",
                   missing="not_applicable" if proof.tracking_status == "not_applicable" else "violated" if proof.tracking_status == "violated" else "not_computed"),
    ]
    if daily_pf is not None:
        statuses = {row.status for row in daily_pf.rows}
        if "violated" in statuses:
            pf_status = "violated"
        elif "incomplete" in statuses:
            pf_status = "unknown"
        elif "passed" in statuses:
            pf_status = "passed"
        else:
            pf_status = "not_applicable"
        items.append(ValidationItem(
            code="DAILY_LINE_POWER_FACTOR", label="逐线日平均功率因数",
            passed=pf_status == "passed", scope=request.region, validation_basis="minute",
            assessment_status=pf_status, limit=daily_pf.threshold,
            explanation="按北京时间自然日累计实算有功与无功电量。逐点低于 0.90 的记录作为告警。",
        ))
    path_check = next(c for c in plan.checks if c.code == "NOMINAL_PATH_AC")
    items.insert(1, validation(path_check.code, path_check.label, path_check.status == "passed", path_check.reason,
                               basis="centralized_reference", actual=path_check.actual, limit=path_check.limit,
                               missing="unknown"))
    if differences:
        guarantee = proof.hard_task.guarantee
        items.append(validation("SINGLE_TASK_CONTINUATION", "储能期末任务续接保证", guarantee == "maintained",
                                proof.hard_task.reason or "每次接纳指令后，均有覆盖全部已设置期末目标的可执行续接证据。",
                                missing="violated" if guarantee == "assumption_violated" else "unknown"))
        tolerance = study.terminal_energy_tolerance_mwh
        deviation = max(differences.values()) if len(proof.steps) == total else None
        met = deviation is not None and deviation <= tolerance
        items.append(ValidationItem(
            code="SINGLE_HARD_TASK", label="储能期末电量目标", passed=met,
            scope=request.region, validation_basis="minute", unit="MWh",
            assessment_status="unknown" if deviation is None else "passed" if met else "violated",
            actual=deviation, limit=tolerance,
            explanation="执行尚未到达期末。" if deviation is None else "取已设置目标的储能实际期末电量与目标的最大偏差。",
        ))
    items.extend(check for check in quality_checks if check.scope == "optimized")
    if fleet.rolling_quality:
        satisfied = sum(q.status == "satisfied" for q in fleet.rolling_quality.values())
        items.append(validation(
            "SINGLE_ROLLING_OPTIMIZATION_QUALITY", "滚动规划最优性精度",
            satisfied == len(fleet.rolling_quality),
            "按实际发起的滚动求解记录判定。复用参考计划时沿用原记录。",
            actual=satisfied, limit=len(fleet.rolling_quality), missing="unknown",
        ))
    overall = all(item.passed for item in items if item.assessment_status != "not_applicable")
    stage("serializing")
    result = SimulationResult(
        metadata=SimulationMetadata(
            scenario_type=request.scenario_type, region=request.region, steps=request.steps,
            dt_hours=step / 60, formulation=request.solver.formulation, dataset_sha256=case.revision,
            profile_kind="frozen_inventory_profile", generated_at=datetime.now(timezone.utc).isoformat(),
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()), single_execution=execution, topology_nodes=nodes, topology_edges=edges,
        computation_quality=quality_report, execution_bill=bill, daily_power_factor=daily_pf,
        execution_network=safety,
        executive_summary=ExecutiveSummary(
            overall_passed=overall, headline=("单微网动态规划与执行闭环校核通过" if overall else
                "外部 PCC 目标未获证，请查看对应窗口的接纳记录" if missing_external else "单微网存在未通过的校核项"),
            optimized_economic_cost_cny=None, reference_plan_cost_cny=reference_cost, optimized_peak_import_mw=max(plan.p_mw),
            total_active_loss_mwh=sum(x.active_loss_mw for x in points) * step / 60,
            minimum_power_factor=min(x.power_factor for x in points),
            minimum_voltage_pu=min(x.minimum_voltage_pu for x in points),
            maximum_voltage_pu=max(x.maximum_voltage_pu for x in points),
        ),
        validation_items=items, timeseries=points,
        comparison={},
        solver={
            "success": True,
            "status": plan.solver_stop_reason,
            "planning_model_version": reference_witness.inputs.version,
            "optimized": _interval_solver_evidence(plan, reference_witness.inputs.version),
        },
    )
    stage("succeeded")
    return result


def _combined_topology(case: ProjectCase, names: list[str]) -> tuple[list[TopologyNode], list[TopologyEdge]]:
    lookup = {microgrid.name: microgrid for microgrid in case.microgrids}
    nodes: list[TopologyNode] = []
    edges: list[TopologyEdge] = []
    for name in names:
        local_nodes, local_edges = _topology(lookup[name], region=name)
        # Regional object IDs are local to their original single-grid version.
        if case.dataset_revision == "research-cluster-v1":
            local_nodes = [
                n.model_copy(update={"id": f"{name}::{n.id}", "label": f"{name} · {n.label}"})
                for n in local_nodes
            ]
            local_edges = [e.model_copy(update={
                "id": f"{name}::{e.id}", "source": f"{name}::{e.source}", "target": f"{name}::{e.target}",
            }) for e in local_edges]
        nodes.extend(local_nodes)
        edges.extend(local_edges)
    return nodes, edges


def _cluster_timeseries(
    case: ProjectCase,
    names: list[str],
    aggregate_renewable: np.ndarray,
    aggregate_import_mw: np.ndarray,
    aggregate_q_mvar: np.ndarray,
    regional_import_mw: dict[str, np.ndarray],
) -> list[ClusterTimeSeriesPoint]:
    lookup = {microgrid.name: microgrid for microgrid in case.microgrids}
    aggregate_load = np.sum(np.vstack([
        np.sum(np.vstack(list(lookup[name].load_p_mw.values())), axis=0)
        for name in names
    ]), axis=0)
    return [
        ClusterTimeSeriesPoint(
            time_hour=float(hour),
            aggregate_load_mw=float(aggregate_load[index]),
            aggregate_renewable_mw=float(aggregate_renewable[index]),
            aggregate_import_mw=float(aggregate_import_mw[index]),
            aggregate_q_mvar=float(aggregate_q_mvar[index]),
            import_limit_mw=float(case.cluster_import_limit_mw),
            regional_import_mw={
                name: float(regional_import_mw[name][index]) for name in names
            },
        )
        for index, hour in enumerate(case.time_hours)
    ]


def _admm_history(result: Any) -> list[ADMMHistoryPoint]:
    return [
        ADMMHistoryPoint(
            iteration=item.iteration,
            primal_residual=item.primal_residual,
            dual_residual=item.dual_residual,
            primal_tolerance=item.primal_tolerance,
            dual_tolerance=item.dual_tolerance,
            fresh_region_count=item.fresh_region_count,
            convergence_streak=item.convergence_streak,
            fallback_regions=list(item.fallback_regions),
            coordination=item.coordination,
        )
        for item in result.history
    ]


def _communication_summary(
    result: Any,
) -> CommunicationSummary:
    metrics = result.communication
    return CommunicationSummary(
        sent=metrics.sent,
        delivered=metrics.delivered,
        dropped=0,
        delayed=0,
        outage_dropped=0,
        stale_uses=metrics.stale_uses,
        fallback_uses=metrics.fallback_uses,
        loss_probability=0.0,
    )


def _run_cluster(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None,
    *,
    input_case: ProjectCase | None = None,
    live_callback: Callable[[dict[str, JsonValue]], None] | None = None,
    trace: ExecutionObserver | None = None,
) -> SimulationResult:
    quality_policy = ComputationQualityPolicy() if request.solver.quality_policy else None
    admm_config = ADMMConfig(
        max_iterations=request.admm_max_iterations, quality_policy=quality_policy,
        network_model="branch-flow-socp-v1",
    )
    _emit(progress_callback, SimulationStage.PREPARING_CASE, "构造集群参数化模拟算例", 1)
    case = apply_physical_events(
        input_case if input_case is not None else build_synthetic_case(steps=request.steps),
        request.events,
    )
    cluster_inputs = (
        capture_cluster_inputs(case)
        if request.patent2_case is None else None
    )
    if live_callback is not None and cluster_inputs is not None:
        live_callback({
            "kind": "cluster_run_inputs",
            "inputs": cluster_inputs.model_dump(mode="json"),
        })
    names = [microgrid.name for microgrid in case.microgrids]
    lookup = {microgrid.name: microgrid for microgrid in case.microgrids}
    capabilities = DispatchCapabilities(storage_enabled=request.storage_enabled)

    _emit(progress_callback, SimulationStage.SOLVING_OPTIMIZED, "求解集中式参考与分布式协调", 2)
    if trace is not None:
        trace.handoff("inputs", "reference", "case_inputs")
    optimized, optimized_details = _solve(
        case,
        names,
        formulation=request.solver.formulation,
        storage_enabled=capabilities.storage_enabled,
        time_limit_seconds=request.solver.time_limit_seconds,
        cluster_coordination=True,
        quality_policy=quality_policy,
        **({"trace": trace} if trace is not None else {}),
    )
    _require_success("cluster optimized", optimized)
    loss_calibration = {
        name: build_coordination_calibration(
            p_loss_mw=optimized.microgrids[name]["loss_mw"],
            q_loss_mvar=optimized.microgrids[name]["reactive_loss_mvar"],
            shunt_nominal_mvar_by_bus=optimized.microgrids[name].get(
                "fixed_shunt_q_nominal_mvar_by_bus"
            ),
            shunt_q_mvar_by_bus=optimized.microgrids[name].get("fixed_shunt_q_mvar_by_bus"),
        )
        for name in names
    }
    communication_config = CommunicationConfig()
    if trace is not None:
        trace.handoff("reference", "admm", "reference_calibration")
    with trace.span("admm") if trace is not None else nullcontext():
        admm = run_admm_coordination(
            case,
            names,
            admm_config=admm_config,
            communication_config=communication_config,
            loss_calibration=loss_calibration,
            storage_enabled=capabilities.storage_enabled,
        )

    _emit(progress_callback, SimulationStage.VALIDATING, "执行集群约束与独立 AC 校核", 3)
    comparison = {
        "optimized_economic_cost_cny": float(optimized.cluster["economic_cost_cny"]),
        "optimized_peak_import_mw": float(optimized.cluster["peak_import_mw"]),
    }
    validation = validate_result(case, optimized, names)
    if trace is not None:
        trace.handoff("reference", "ac_check", "candidate_plan")
    with trace.span("ac_check") if trace is not None else nullcontext():
        ac_validation = validate_ac_dispatch(case, optimized, names)
    items = [
        item.model_copy(update={"validation_basis": "centralized_reference"})
        for name in names
        for item in _validation_items(name, validation, ac_validation, case.assumptions.pf_min)
    ]
    quality_report, quality_checks = _reference_quality(
        quality_policy, optimized_details, admm.quality_budgets,
    )
    items.extend(quality_checks)
    plan_times = tuple(float(t * 60) for t in case.time_hours)
    reference_limit = assess_cluster_import(
        stage="admm_reference",
        expected_regions=names,
        trajectories=tuple(
            RegionalImport(
                name,
                plan_times,
                tuple(float(v) for v in admm.p_references_mw[name]),
                (bool(admm.converged),) * len(plan_times),
            )
            for name in names
        ),
        limit_mw=case.cluster_import_limit_mw,
    )
    centralized_limit = assess_cluster_import(
        stage="centralized_reference",
        expected_regions=names,
        trajectories=tuple(
            RegionalImport(
                name,
                plan_times,
                tuple(float(v) for v in optimized.microgrids[name]["p_grid_mw"]),
                (bool(ac_validation["passed"]),) * len(plan_times),
            )
            for name in names
        ),
        limit_mw=case.cluster_import_limit_mw,
    )
    if trace is not None:
        trace.handoff("admm", "execution", "reference_plan")
    reference_points = _cluster_timeseries(
        case, names, np.sum([admm.schedules[name].renewable_used_mw for name in names], axis=0),
        admm.aggregate_import_mw, admm.aggregate_q_mvar, admm.p_references_mw,
    )
    if live_callback is not None:
        live_callback({"kind": "cluster_reference", "interval_minutes": case.assumptions.dt_hours * 60,
                       "points": [p.model_dump(mode="json") for p in reference_points]})
    execution = run_cluster_execution(
        case,
        admm,
        sample_step_seconds=request.sample_step_seconds,
        disturbance=request.disturbance,
        regional_plan_workers=request.regional_plan_workers,
        storage_enabled=capabilities.storage_enabled,
        time_limit_seconds=request.solver.time_limit_seconds,
        packaged_inputs=input_case is None,
        events=request.events,
        admm_config=admm_config,
        live=live_callback,
        **({"trace": trace} if trace is not None else {}),
        communication_config=communication_config,
        loss_calibration=loss_calibration,
        progress=lambda label: _emit(
            progress_callback, SimulationStage.VALIDATING, label, 3
        ),
        rolling_progress=lambda observation: _emit(
            progress_callback,
            SimulationStage.VALIDATING,
            {
                "preparing": "滚动协调：更新目标并校核设备计划",
                "executing": "滚动执行：计算设备响应并反馈电量",
                "completed": "滚动窗口执行与反馈完成",
                "stopped": "滚动计算已中止，正在整理已有校核证据",
            }[observation.phase],
            3,
            rolling=observation,
        ),
    )
    cluster_validation = summarize_cluster_validation(
        (
            centralized_limit,
            reference_limit,
            *(stage.cluster_import for stage in execution.stages),
        ),
        scope="hierarchical_execution",
    )
    cluster_limit_passed = cluster_validation.assessed_scope_status == "passed"
    items.append(
        ValidationItem(
            code="CLUSTER_IMPORT_LIMIT",
            label="集群受电通道容量",
            passed=reference_limit.status == "passed",
            actual=reference_limit.peak_import_mw,
            limit=float(case.cluster_import_limit_mw),
            unit="MW",
            scope="cluster",
            explanation="三区域协调参考的总受电功率不超过集群通道上限",
            validation_basis="admm_reference",
        )
    )
    items.append(ValidationItem(
        code="ADMM_CONVERGENCE",
        label="分布式协调收敛",
        passed=bool(admm.converged),
        actual=admm.stop_reason,
        limit="residual_tolerances_met",
        scope="cluster",
        explanation="ADMM 原始残差和对偶残差连续满足收敛容差",
        validation_basis="admm_reference",
    ))
    stage_labels = {"day_ahead": "日前落实", "intraday": "日内更新", "minute": "分钟响应"}
    for stage in execution.stages:
        label = stage_labels[stage.stage]
        items.append(ValidationItem(
            code=f"EXECUTION_{stage.stage.upper()}", label=f"{label}综合校核",
            passed=stage.status == "passed", actual=stage.status, limit="passed",
            scope="cluster", validation_basis=stage.stage, assessment_status=stage.status,
            explanation=stage.reason or f"{label}：区域设备、网络、目标跟踪与集群受电联合校核；模拟执行。",
        ))
        items.append(ValidationItem(
            code=f"EXECUTION_IMPORT_{stage.stage.upper()}", label=f"{label}集群受电通道",
            passed=stage.cluster_import.status == "passed", actual=stage.cluster_import.peak_import_mw,
            limit=stage.cluster_import.limit_mw, unit="MW", scope="cluster",
            validation_basis=stage.stage, assessment_status=stage.cluster_import.status,
            explanation="按各区域落实后的同步受电功率重新汇总，未采用 ADMM 目标值替代。",
        ))
        for region in stage.regions:
            if not region.checks:
                items.append(ValidationItem(
                    code=f"EXECUTION_{stage.stage.upper()}_UNAVAILABLE", label=f"{label}执行证据",
                    passed=False, actual=region.status, scope=region.region,
                    validation_basis=stage.stage, assessment_status=region.status,
                    explanation=region.reason,
                ))
            for check in region.checks:
                items.append(ValidationItem(
                    code=f"{stage.stage.upper()}_{check.code}", label=f"{label} · {check.label}",
                    passed=check.status == "passed", actual=check.actual, limit=check.limit,
                    unit=check.unit, scope=region.region, validation_basis=stage.stage,
                    assessment_status=check.status,
                    explanation=(check.reason or region.reason or "基于本阶段区域计划或模拟设备响应校核。")
                    + (f" 实际 {check.actual:.6g} {check.unit}，上限 {check.limit:.6g} {check.unit}。"
                       if check.actual is not None and check.limit is not None else ""),
                ))
    overall_passed = bool(
        validation["passed"]
        and ac_validation["passed"]
        and admm.converged
        and cluster_limit_passed
        and execution.status == "passed"
        and all(item.passed for item in items)
    )

    _emit(progress_callback, SimulationStage.SERIALIZING, "整理集群协调与通信轨迹", 4)
    nodes, edges = _combined_topology(case, names)
    chosen_region = lookup[request.region]
    points = _timeseries(case, chosen_region, optimized)
    surrogate_objective = float(
        sum(schedule.local_objective_cny for schedule in admm.schedules.values())
    )
    centralized_cost = float(optimized.cluster["economic_cost_cny"])
    if any(schedule.economic_cost is None for schedule in admm.schedules.values()):
        raise ValueError("ADMM reference is missing versioned economic accounting")
    reference_economics = assess_reference_economics(
        (schedule.economic_cost for schedule in admm.schedules.values()),
        centralized_economic_cost_cny=centralized_cost,
        surrogate_objective_cny=surrogate_objective,
        converged=admm.converged,
    )
    realization_costs = [r.economic_cost_cny for r in execution.stages[0].regions]
    available_costs = [cost for cost in realization_costs if cost is not None]
    reference_economics = replace(
        reference_economics,
        realized_regional_economic_cost_cny=sum(available_costs)
        if len(available_costs) == len(names) else None,
        realization_status="computed" if len(available_costs) == len(names)
        else "unavailable" if admm.converged else "not_computed",
    )
    normalized_comparison = dict(comparison)
    normalized_comparison.update(
        {
            "admm_iterations": float(admm.iterations),
            "admm_coordination_updates": float(admm.coordination_updates),
            # Compatibility aliases now use the same declared economic formula.
            # The typed assessment labels their aggregate surrogate scope explicitly.
            "distributed_reference_cost_cny": reference_economics.reference.economic_cost_cny,
            "distributed_surrogate_objective_cny": surrogate_objective,
        }
    )
    if reference_economics.gap_percent is not None:
        normalized_comparison["distributed_reference_cost_gap_percent"] = (
            reference_economics.gap_percent
        )
    scenario_label = f"{len(names)} 区域集群协调"
    result = SimulationResult(
        computation_quality=quality_report,
        cluster_inputs=cluster_inputs,
        reference_economics=reference_economics,
        cluster_validation=cluster_validation,
        cluster_execution=execution,
        coordination_snapshot=admm.coordination_snapshot,
        economic_accounting_version=ACCOUNTING_VERSION,
        metadata=SimulationMetadata(
            dataset_sha256=case.dataset_sha256,
            profile_kind=case.profile_kind,
            generated_at=datetime.now(timezone.utc).isoformat(),
            scenario_type=request.scenario_type,
            region=",".join(names),
            steps=request.steps,
            dt_hours=case.assumptions.dt_hours,
            formulation=request.solver.formulation,
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        executive_summary=ExecutiveSummary(
            overall_passed=overall_passed,
            headline=f"{scenario_label}：协调计划、日内与分钟级模拟执行校核通过"
            if overall_passed
            else f"{scenario_label}存在未通过项",
            optimized_economic_cost_cny=float(comparison["optimized_economic_cost_cny"]),
            optimized_peak_import_mw=float(comparison["optimized_peak_import_mw"]),
            total_active_loss_mwh=float(optimized.cluster["total_active_loss_mwh"]),
            minimum_power_factor=float(
                min(validation["microgrids"][name]["minimum_power_factor"] for name in names)
            ),
            minimum_voltage_pu=float(
                min(validation["microgrids"][name]["minimum_voltage_pu"] for name in names)
            ),
            maximum_voltage_pu=float(
                max(validation["microgrids"][name]["maximum_voltage_pu"] for name in names)
            ),
        ),
        topology_nodes=nodes,
        topology_edges=edges,
        validation_items=items,
        comparison={key: float(value) for key, value in normalized_comparison.items()},
        solver={
            "success": optimized.success and admm.converged,
            "status": optimized.status,
            "message": optimized.message,
            "mip_gap": optimized.mip_gap,
            "model_size": optimized.model_size,
            "optimized": optimized_details,
            "admm_stop_reason": admm.stop_reason,
        },
        timeseries=points,
        cluster_timeseries=reference_points,
        admm_history=_admm_history(admm),
        communication=_communication_summary(admm),
    )
    _emit(progress_callback, SimulationStage.SUCCEEDED, "仿真与校核完成", 5)
    return result


def _run_fleet_cluster(
    request: ResearchSimulationRequest,
    profile: ClusterFleetProfile,
    progress: ProgressCallback | None,
    live: Callable[[dict[str, JsonValue]], None] | None = None,
    trace: ExecutionObserver | None = None,
) -> SimulationResult:
    if request.scenario_type is not ScenarioType.CLUSTER_COORDINATION:
        raise ValueError("joint fleet profiles require cluster coordination")
    request.validate_joint_formulation()
    first = profile.profiles[0][1].study
    if first.periods != request.steps:
        raise ValueError("cluster request length differs from the saved profile")
    settings = request.disturbance or DisturbanceSettings()
    sampling = SecondInputPolicy(step_seconds=request.sample_step_seconds, **settings.model_dump())
    _emit(progress, SimulationStage.PREPARING_CASE, "正在装配集群各区域的多设备模型", 1)

    step = first.step_minutes
    total = first.periods * step
    studies = {name: profile_load_events(member.study, name, request.events) for name, member in profile.profiles}
    timeline: list[ClusterTimeSeriesPoint] = []
    hours = first.step_minutes / 60
    horizon = (profile.rolling_horizon_intervals or first.periods) * step
    observer = FleetLiveEvidence(live, tuple(studies), total, step, horizon, sampling) if live else None
    quality_policy = ComputationQualityPolicy() if request.solver.quality_policy else None

    def on_window(window: FleetClusterWindow) -> None:
        report(window.start_minute, window.start_minute)
        if window.start_minute == 0 and window.regions:
            plans = window.regions
            origin = first.start.hour + first.start.minute / 60
            timeline.extend(ClusterTimeSeriesPoint(
                time_hour=origin + period * hours,
                aggregate_load_mw=sum(sum(study.p_load_mw[period]) for study in studies.values()),
                aggregate_renewable_mw=sum(
                    plan.resource_p_mw[device.id][period]
                    for plan in plans for device in (*studies[plan.region].wind, *studies[plan.region].pv)
                ),
                aggregate_import_mw=sum(plan.p_mw[period] for plan in plans),
                aggregate_q_mvar=sum(plan.q_mvar[period] for plan in plans),
                import_limit_mw=profile.import_limit_mw,
                regional_import_mw={plan.region: plan.p_mw[period] for plan in plans},
            ) for period in range(first.periods))
            if live:
                live({"kind": "cluster_reference", "interval_minutes": step,
                      "points": [p.model_dump(mode="json") for p in timeline]})
        if observer:
            observer.window_record(window)

    def on_step(record: ClusterSafetyStep) -> None:
        if observer:
            observer.cycle(record)
        if (record.minute + 1) % 5 == 0:
            report(record.minute, record.minute + 1)

    def report(minute: int, completed: int) -> None:
        start = (minute // first.step_minutes) * first.step_minutes
        _emit(progress, SimulationStage.VALIDATING, f"联合规划与分钟执行（已完成 {completed} / {total} 分钟）", 3, rolling=RollingProgress(
            current_window=start // first.step_minutes + 1,
            completed_windows=completed // first.step_minutes,
            total_windows=first.periods,
            start_minute=start,
            end_minute=start + first.step_minutes,
            total_minutes=total,
            phase="completed" if completed == start + first.step_minutes else "executing",
        ))

    feedback = execute_cluster_profiles(
        profile.profiles, import_limit_mw=profile.import_limit_mw,
        min_power_factor=profile.min_power_factor, storage_enabled=request.storage_enabled,
        solver_seconds=request.solver.time_limit_seconds, external_policy=sampling,
        startup_generation_fraction=profile.startup_generation_fraction,
        backup_mode=profile.backup_mode,
        network_objective=profile.network_objective,
        events=tuple(request.events),
        on_initial=observer.initial if observer else None,
        on_window=on_window, on_step=on_step,
        quality_policy=quality_policy,
        trace=trace,
    )
    execution = report_cluster_fleet(
        feedback, update_minutes=first.step_minutes, storage_enabled=request.storage_enabled,
        sampling=sampling, revision=profile.revision, studies=studies,
        rolling_horizon_intervals=profile.rolling_horizon_intervals,
    )
    objective_report = (
        report_cluster_objectives(profile.network_objective, feedback, studies)
        if profile.network_objective is not None else None
    )
    if not feedback.windows:
        return _fleet_unassessed_result(
            request, profile.revision, first.step_minutes, execution, feedback.safety.failure,
        ).model_copy(update={"cluster_objectives": objective_report})
    if not feedback.windows[0].regions:
        window = feedback.windows[0]
        result = _fleet_unassessed_result(
            request, profile.revision, first.step_minutes, execution, window.failure,
            unproven_plan="联合参考计划", ac_assessed=window.ac_assessed,
        ).model_copy(update={"cluster_objectives": objective_report})
        if window.failed_quality is not None:
            quality, checks = _reference_quality(
                quality_policy, {"optimization_quality": (window.failed_quality,)},
            )
            return result.model_copy(update={
                "computation_quality": quality, "validation_items": [*result.validation_items, *checks],
            })
        return result
    plans = feedback.windows[0].regions
    quality_report, quality_checks = _reference_quality(
        quality_policy, {"optimization_quality": plans[0].optimization_quality},
    )
    voltage = [
        bounds for step in feedback.safety.steps for trace in step.simulation
        for sample in trace.network if sample.status == "certified"
        for bounds in sample.voltage_bounds_pu
    ]
    nodes, edges = [], []
    for region, (_, saved) in zip(feedback.safety.domain.regions, profile.profiles, strict=True):
        network = region.network
        labels = {bus.id: bus.name for bus in saved.region.nodes}
        nodes.extend(TopologyNode(id=f"{region.region}/{bus}", label=labels[bus],
                                  kind="pcc" if i == network.slack else "main", region=region.region)
                     for i, bus in enumerate(network.buses))
        edges.extend(TopologyEdge(
            id=f"{region.region}/{network.buses[branch.parent]}:{network.buses[branch.child]}",
            source=f"{region.region}/{network.buses[branch.parent]}",
            target=f"{region.region}/{network.buses[branch.child]}",
            resistance_pu=branch.r_pu, reactance_pu=branch.x_pu, capacity_mva=branch.rating_mva,
            tap_ratio=branch.tap, region=region.region,
        ) for branch in network.branches)
    loss = hours * sum(
        plan.p_mw[t] + sum(row[t] for row in plan.resource_p_mw.values())
        - sum(studies[plan.region].p_load_mw[t])
        for plan in plans for t in range(first.periods)
    )
    passed = (execution.status == "passed" and all(w.status == "passed" for w in execution.rolling_updates)
              and all(check.passed for check in quality_checks))
    joint_ac = next(c for c in plans[0].checks if c.code == "JOINT_FORECAST_AC")
    minute_stage = next(stage for stage in execution.stages if stage.stage == "minute")
    minute_checks = [
        ValidationItem(
            code=check.code, label=check.label, passed=check.status == "passed",
            scope=region.region, validation_basis="minute", assessment_status=check.status,
            explanation=check.reason, actual=check.actual, limit=check.limit, unit=check.unit,
        )
        for region in minute_stage.regions for check in region.checks
        if check.code.startswith("STORAGE_TERMINAL_ENERGY:") or check.code in {"P_TRACKING", "Q_TRACKING"}
    ]
    _emit(progress, SimulationStage.SERIALIZING, "正在整理联合执行证据", 4)
    return SimulationResult(
        cluster_objectives=objective_report,
        metadata=SimulationMetadata(
            generated_at=datetime.now(timezone.utc).isoformat(), scenario_type=request.scenario_type,
            region=request.region, steps=first.periods, dt_hours=hours, formulation=request.solver.formulation,
            dataset_sha256=profile.revision, profile_kind="fleet_joint_interval",
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        executive_summary=ExecutiveSummary(
            overall_passed=passed, headline=("联合规划与多设备执行完成" if passed else
                "联合执行存在越限项目" if execution.status == "violated" else "联合执行已记录待核项目"),
            optimized_economic_cost_cny=sum(plan.economic_cost_cny or 0 for plan in plans),
            optimized_peak_import_mw=max(p.aggregate_import_mw for p in timeline),
            total_active_loss_mwh=objective_report.reference.active_loss_mwh
            if objective_report and objective_report.reference else loss,
            minimum_power_factor=min(p.aggregate_import_mw / hypot(p.aggregate_import_mw, p.aggregate_q_mvar)
                                     if p.aggregate_import_mw or p.aggregate_q_mvar else 1.0 for p in timeline),
            minimum_voltage_pu=min((v.low for v in voltage), default=None),
            maximum_voltage_pu=max((v.high for v in voltage), default=None),
        ),
        computation_quality=quality_report,
        topology_nodes=nodes, topology_edges=edges, timeseries=[], cluster_timeseries=timeline,
        validation_items=[ValidationItem(
            code="JOINT_FORECAST_AC", label="联合参考计划独立 AC 校核", passed=joint_ac.status == "passed",
            scope="cluster", validation_basis="centralized_reference", assessment_status=joint_ac.status,
            actual=joint_ac.actual, limit=joint_ac.limit,
            explanation=joint_ac.reason + "已按同一分钟核对各区域网络及集群并网点的合计受电功率和功率因数。",
        ), ValidationItem(
            code="CLUSTER_FLEET_EXECUTION", label="联合计划采用与物理执行", passed=passed,
            scope="cluster", validation_basis="minute",
            assessment_status="passed" if passed else "violated" if execution.status == "violated" else "unknown",
            explanation=feedback.safety.failure or "已记录各区域独立设备状态与联合交流校核。",
        ), *minute_checks, *quality_checks],
        solver={"method": "joint_interval_dispatch", "solver": "SCIP",
                "optimality_scope": "forecast_reserve_planning_model",
                "status": plans[0].solver_stop_reason}, comparison={},
        cluster_execution=execution,
    )


def _with_storage_energy_results(
    result: SimulationResult,
    profiles: tuple[tuple[str, FleetProfile, tuple[dict[str, float], ...]], ...],
) -> SimulationResult:
    checks = []
    rows = []
    for region, profile, states in profiles:
        if profile.storage_energy_events is None:
            continue
        labels = {device.id: device.name for device in profile.region.resources}
        for event in profile.energy_events():
            actual, outcome = event.assess(states)
            row = StorageEnergyEventResult(
                event_id=event.event_id, region=region, device_id=event.device_id,
                device_name=labels[event.device_id], deadline_minute=event.deadline_minute,
                target_mwh=event.target_mwh, tolerance_mwh=event.tolerance_mwh, actual_mwh=actual,
                status=outcome,
            )
            rows.append(row)
            if result.local_operation is None:
                met = outcome == "met"
                checks.append(ValidationItem(
                    code=f"STORAGE_ENERGY_EVENT:{row.event_id}", label=f"{row.device_name}储能电量目标",
                    passed=met, scope=region, actual=actual, unit="MWh", validation_basis="minute",
                    assessment_status="unknown" if actual is None else "passed" if met else "violated",
                    explanation=f"第 {row.deadline_minute} 分钟结束时目标为 {row.target_mwh:g} ± {row.tolerance_mwh:g} MWh。",
                ))
    if not rows and not any(profile.storage_energy_events is not None for _, profile, _ in profiles):
        return result
    summary = result.executive_summary
    if any(not check.passed for check in checks):
        summary = summary.model_copy(update={
            "overall_passed": False, "headline": summary.headline + "，储能电量事件未全部完成",
        })
    return result.model_copy(update={
        "storage_energy_event_results": tuple(rows), "executive_summary": summary,
        "validation_items": [*result.validation_items, *checks],
    })


def _run_local_rules(
    request: ResearchSimulationRequest, profiles: tuple[tuple[str, FleetProfile], ...],
    revision: str, progress: ProgressCallback | None, cluster: ClusterFleetProfile | None = None,
) -> SimulationResult:
    first = profiles[0][1].study
    if any((p.study.start, p.study.periods) != (first.start, request.steps) for _, p in profiles):
        raise ValueError("现行运行成员的起点与时段必须对齐")
    settings = request.disturbance or (
        DisturbanceSettings() if cluster or first.safe_start else DisturbanceSettings(load_fraction=0, renewable_fraction=0)
    )
    sampling = SecondInputPolicy(step_seconds=request.sample_step_seconds, **settings.model_dump())
    _emit(progress, SimulationStage.PREPARING_CASE, "装配现行运行规则与网络", 1)
    evidence, networks, daily_pf, safety = run_local_operation(profiles, sampling, request.events,
        cluster.import_limit_mw if cluster else first.pcc_max_mw,
        cluster.min_power_factor if cluster else first.min_power_factor,
        lambda minute: _emit(progress, SimulationStage.VALIDATING, f"现行规则与交流潮流已计算 {minute} 分钟", 3))
    rows = [row for region in evidence.regions.values() for row in region]
    headline = "现行运行未完成" if evidence.failure else "现行运行已完成"
    if evidence.joint_violation_minutes or any(row.violations for row in rows):
        headline += "，存在越限"
    nodes, edges = [], []
    for name, profile in profiles:
        network, identity = networks[name]
        labels = {node.id: node.name for node in profile.region.nodes}
        prefix = name + "/" if cluster else ""
        nodes.extend(TopologyNode(id=prefix + bus, label=labels[bus], kind="pcc" if i == network.slack else "main",
                                  region=name) for i, bus in enumerate(network.buses))
        edges.extend(TopologyEdge(id=prefix + key, source=prefix + network.buses[line.parent],
                                  target=prefix + network.buses[line.child], resistance_pu=line.r_pu,
                                  reactance_pu=line.x_pu, capacity_mva=line.rating_mva, tap_ratio=line.tap,
                                  branch_kind="transformer" if kind == "transformer" else "line", region=name)
                     for key, kind, line in zip(identity.branch_ids, identity.branch_kinds, network.branches, strict=True))
    result = SimulationResult(
        metadata=SimulationMetadata(generated_at=datetime.now(timezone.utc).isoformat(), scenario_type=request.scenario_type,
            region=request.region, steps=request.steps, dt_hours=first.step_minutes / 60, formulation="local_operating_rules",
            dataset_sha256=revision, profile_kind="local-pv-v1"),
        request=SimulationRequestRecord.model_validate(request.model_dump()), local_operation=evidence,
        daily_power_factor=daily_pf,
        execution_network=safety if cluster is None else None,
        execution_bill=local_execution_bill(evidence, profiles[0][1].billing_inputs(sampling, request.events))
        if cluster is None else None,
        executive_summary=ExecutiveSummary(
            overall_passed=False, assessment_status="not_applicable",
            headline=headline,
            optimized_economic_cost_cny=None, optimized_peak_import_mw=None,
            total_active_loss_mwh=None if evidence.failure else sum(row.loss_mwh for row in rows),
            minimum_power_factor=evidence.minimum_pf, minimum_voltage_pu=min((r.min_voltage_pu for r in rows), default=None),
            maximum_voltage_pu=max((r.max_voltage_pu for r in rows), default=None)),
        validation_items=[], timeseries=[], topology_nodes=nodes, topology_edges=edges, comparison={}, solver={},
    )
    return _with_storage_energy_results(result, tuple(
        (name, p, tuple(r.storage_mwh for r in evidence.regions[name])) for name, p in profiles
    ))


def run_simulation(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None = None,
    *, input_case: ProjectCase | FleetProfile | ClusterFleetProfile | None = None, live_callback: Callable[[dict[str, JsonValue]], None] | None = None,
    trace: ExecutionObserver | None = None,
) -> SimulationResult:
    """按场景运行优化与协调流程，并返回统一网页契约。"""
    # Replaying a stored request or an unvalidated model_copy is a new execution.
    request_type = (ResearchSimulationRequest if input_case is not None
                    and not isinstance(request, SimulationRequest) else SimulationRequest)
    request = request_type.model_validate(request.model_dump())
    if (
        input_case is None and request.scenario_type is ScenarioType.SINGLE_MICROGRID
        and request.single_boundary is None and request.single_research is None
    ):
        input_case = packaged_single_profile(request.region, request.steps)
        request = request.model_copy(update={
            "solver": request.solver.model_copy(update={"quality_policy": ComputationQualityPolicy().version}),
        })
    if isinstance(input_case, FleetProfile):
        if input_case.study.local_rules:
            if request.scenario_type is not ScenarioType.SINGLE_MICROGRID:
                raise ValueError("单微网现行运行需要单微网任务")
            return _run_local_rules(request, ((request.region, input_case),), input_case.revision, progress_callback)
        result = _run_fleet_microgrid(request, input_case, progress_callback, live_callback, trace)
        return _with_storage_energy_results(result, ((
            request.region, input_case, single_energy_history(result.single_execution),
        ),))
    if isinstance(input_case, ClusterFleetProfile):
        if any(p.study.local_rules for _, p in input_case.profiles):
            if request.scenario_type is not ScenarioType.CLUSTER_COORDINATION:
                raise ValueError("集群现行运行需要集群任务")
            result = _run_local_rules(request, input_case.profiles, input_case.revision, progress_callback, input_case)
        else:
            result = _run_fleet_cluster(request, input_case, progress_callback, live_callback, trace)
            energy_history = cluster_energy_history(result.cluster_execution)
            result = _with_storage_energy_results(result, tuple(
                (region, profile, energy_history.get(region, ()))
                for region, profile in input_case.profiles
            ))
        if input_case.tie_names and result.local_operation is None:
            reason = "按各区域并网点合计计算。以下跨区联络线仅登记端点，缺运行方式和电气参数：" + "、".join(input_case.tie_names)
            check = ValidationItem(code="INTERREGION_TIE_FLOW", label="跨区联络线潮流与容量",
                                   passed=False, scope="cluster", assessment_status="not_computed",
                                   validation_basis="minute", explanation=reason)
            summary = result.executive_summary.model_copy(update={
                "overall_passed": False, "headline": result.executive_summary.headline + "；跨区联络线待校核",
            })
            return result.model_copy(update={"validation_items": [*result.validation_items, check],
                                             "executive_summary": summary})
        return result
    if request.scenario_type is ScenarioType.CLUSTER_COORDINATION and request.steps < 4:
        raise ValueError("cluster scenarios require at least four time steps for joint planning")
    if input_case is not None and input_case.dataset_revision == "research-cluster-v1":
        if request.scenario_type is not ScenarioType.CLUSTER_COORDINATION:
            raise ValueError("自组合集群只支持正常集群协调实验")
        if request.region not in {mg.name for mg in input_case.microgrids}:
            raise ValueError("关注区域不在组合集群中")
    if request.patent2_case is not None:
        if input_case is not None:
            raise ValueError("patent2 inputs are fixed by the recorded study scenario")
        input_case = build_example(request.patent2_case)
        inputs = describe_example(request.patent2_case, input_case)
        if live_callback is not None:
            live_callback({"kind": "cluster_study", "inputs": inputs.model_dump(mode="json")})
        from .bootstrap.adapters.patent2_example import source_digest
        digest = source_digest()
        def example_progress(update: ProgressUpdate) -> None:
            if progress_callback is not None:
                progress_callback(update.model_copy(update={
                    "stage": SimulationStage.VALIDATING,
                    "label": "正在重放序列化执行证据（完整安全链复验，可能需要数分钟）",
                }) if update.stage is SimulationStage.SUCCEEDED else update)
        result = _run_cluster(request, example_progress, input_case=input_case, live_callback=live_callback, trace=trace)
        evidence = finish_example(inputs, result.cluster_execution, code_sha256=digest)
        _emit(progress_callback, SimulationStage.SUCCEEDED, "实施例计算与证据整理完成", 5)
        return result.model_copy(update={"patent2_evidence": evidence})
    validate_scenario_events(
        request.scenario_type.value,
        request.region,
        request.events,
        available_regions=[mg.name for mg in input_case.microgrids]
        if input_case is not None
        else None,
    )
    if input_case is not None and len(input_case.time_hours) != request.steps:
        raise ValueError("explicit case length must match requested steps")
    if request.scenario_type is ScenarioType.SINGLE_MICROGRID:
        return _run_single_microgrid(request, progress_callback, input_case=input_case, live_callback=live_callback, trace=trace)
    if request.scenario_type is ScenarioType.CLUSTER_COORDINATION:
        return _run_cluster(
            request, progress_callback,
            input_case=input_case, live_callback=live_callback, trace=trace,
        )
    raise ValueError(f"unsupported scenario type: {request.scenario_type}")


__all__ = [
    "ADMMHistoryPoint", "ClusterTimeSeriesPoint", "CommunicationSummary",
    "ExecutiveSummary",
    "ProgressCallback", "ProgressUpdate", "ScenarioType",
    "SimulationMetadata", "SimulationRequest", "SimulationResult", "SimulationStage",
    "SolverFormulation", "SolverOptions", "TimeSeriesPoint", "TopologyEdge",
    "TopologyNode", "ValidationItem", "run_simulation",
]
