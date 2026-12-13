"""Simulation result and archived consumer-facing evidence contracts."""

from __future__ import annotations

from typing import Any, Literal, cast

from pydantic import Field, model_validator

from oilfield_energy.modules.dispatch.contracts import (
    ComputationQualityReport,
    CoordinationIterationTrace,
    CoordinationSnapshot,
    ReferenceEconomics,
)
from oilfield_energy.modules.power_flow.api import DailyPowerFactorAssessment
from oilfield_energy.modules.power_flow.contracts import (
    ClusterValidation,
    ExecutionNetworkAssessment,
)
from oilfield_energy.modules.reporting.api import current_result_view
from oilfield_energy.modules.studies.contracts import (
    ClusterRunInputs,
    ClusterTimeSeriesPoint,
    CommunicationEventExecution,
    DisturbanceSettings,
    Patent2Evidence,
    RegionId,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterExecution,
    ClusterObjectiveReport,
)
from oilfield_energy.workflows.research_case.contracts import OperatingEvidence
from oilfield_energy.workflows.single_execution.api import archived_network_assessment
from oilfield_energy.workflows.single_execution.contracts import (
    ExecutionBill,
    SingleExecution,
)

from .contracts import (
    ContractModel,
    RecordedScenarioType,
    ScenarioType,
    SimulationRequestRecord,
    SolverFormulation,
)
from .result_evidence import (
    archived_execution_bill,
    archived_local_network_assessment,
    local_execution_bill,
)

SCHEMA_VERSION = "4.0.0"
# Supported v2 archives are projected to the current contract before validation.
SINGLE_SCHEMA_VERSIONS = frozenset({SCHEMA_VERSION})
SIMULATED_DATA_NOTICE = "全部网络与运行数据均为参数化模拟数据，不代表实际油田数据。"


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
    validation_basis: (
        Literal["centralized_reference", "admm_reference", "day_ahead", "intraday", "minute"] | None
    ) = None
    assessment_status: (
        Literal["passed", "violated", "unknown", "not_computed", "not_applicable"] | None
    ) = None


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
    research_run: ResearchRunIdentity | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class ExecutiveSummary(ContractModel):
    overall_passed: bool
    assessment_status: Literal["not_applicable"] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="When not applicable, overall_passed is false and carries no verdict.",
    )
    headline: str
    optimized_economic_cost_cny: float | None
    reference_plan_cost_cny: float | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    optimized_peak_import_mw: float | None
    total_active_loss_mwh: float | None
    minimum_power_factor: float | None
    minimum_voltage_pu: float | None
    maximum_voltage_pu: float | None


class SimulationResult(ContractModel):
    cluster_objectives: ClusterObjectiveReport | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    execution_network: ExecutionNetworkAssessment | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    daily_power_factor: DailyPowerFactorAssessment | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    execution_bill: ExecutionBill | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    local_operation: OperatingEvidence | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    storage_energy_event_results: tuple[StorageEnergyEventResult, ...] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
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
    cluster_timeseries: list[ClusterTimeSeriesPoint] = Field(
        default_factory=list[ClusterTimeSeriesPoint]
    )
    admm_history: list[ADMMHistoryPoint] = Field(default_factory=list[ADMMHistoryPoint])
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
    def explicit_single_version(cls, value: object) -> object:
        if isinstance(value, dict):
            value = current_result_view(cast(dict[str, object], value), SCHEMA_VERSION)
            metadata: object = value.get("metadata")
            if isinstance(metadata, dict):
                fields = cast(dict[str, object], metadata)
                if (
                    fields.get("scenario_type") == "single_microgrid"
                    and fields.get("schema_version") not in SINGLE_SCHEMA_VERSIONS
                ):
                    raise ValueError("historical single results require the archived environment")
        return value

    @model_validator(mode="after")
    def current_single_evidence(self) -> "SimulationResult":
        if self.execution_network is None and self.metadata.scenario_type == "single_microgrid":
            if self.local_operation and len(self.local_operation.regions) == 1:
                self.execution_network = archived_local_network_assessment(self.local_operation)
            elif self.single_execution:
                self.execution_network = archived_network_assessment(
                    self.single_execution, self.request.sample_step_seconds
                )
        if (
            self.local_operation
            and self.execution_bill is None
            and self.metadata.scenario_type == "single_microgrid"
        ):
            self.execution_bill = local_execution_bill(self.local_operation)
        elif (
            self.single_execution
            and self.execution_bill is None
            and self.single_execution.completed_minutes
        ):
            self.execution_bill = archived_execution_bill(self.single_execution)
        if self.execution_bill is not None or self.execution_network is not None:
            if self.single_execution:
                coverage = (
                    self.single_execution.completed_minutes,
                    self.single_execution.total_minutes,
                )
            elif self.local_operation and len(self.local_operation.regions) == 1:
                coverage = (
                    len(next(iter(self.local_operation.regions.values()))),
                    self.local_operation.requested_minutes,
                )
            else:
                raise ValueError("single execution evidence lacks a matching run")
            for record in (self.execution_bill, self.execution_network):
                if record is not None and (
                    self.metadata.scenario_type != "single_microgrid"
                    or coverage != (record.completed_minutes, record.requested_minutes)
                ):
                    raise ValueError("evidence coverage differs from the execution record")
            if (
                self.execution_network
                and self.execution_network.sample_seconds != self.request.sample_step_seconds
            ):
                raise ValueError("network observation sampling differs from the declared clock")
        if self.executive_summary.assessment_status == "not_applicable" and (
            self.local_operation is None
            or self.executive_summary.overall_passed
            or self.validation_items
        ):
            raise ValueError(
                "unassessed results require local operating evidence and no validation verdict"
            )
        if self.local_operation is not None:
            if (
                self.metadata.profile_kind != "local-pv-v1"
                or self.single_execution
                or self.cluster_execution
                or self.local_operation.sample_seconds != self.request.sample_step_seconds
                or self.local_operation.requested_minutes != self.request.steps * 15
            ):
                raise ValueError(
                    "local operating evidence differs from the recorded execution mode or clock"
                )
        execution = self.single_execution or self.cluster_execution
        if (
            execution
            and execution.policy.second_inputs.step_seconds != self.request.sample_step_seconds
        ):
            raise ValueError("execution sampling step differs from the recorded request")
        if execution and self.request.disturbance is not None:
            actual = execution.policy.second_inputs.model_dump(
                include=set(DisturbanceSettings.model_fields)
            )
            if actual != self.request.disturbance.model_dump():
                raise ValueError("execution disturbance differs from the recorded request")
        if (
            self.cluster_execution
            and self.request.regional_plan_workers is not None
            and self.cluster_execution.algorithm_version != "fleet-joint-interval-v1"
        ):
            if (
                self.cluster_execution.policy.regional_plan_workers
                != self.request.regional_plan_workers
            ):
                raise ValueError("regional planning parallelism differs from the recorded request")
        if self.metadata.scenario_type is ScenarioType.SINGLE_MICROGRID:
            if self.metadata.schema_version not in SINGLE_SCHEMA_VERSIONS or (
                self.single_execution is None and self.local_operation is None
            ):
                raise ValueError(
                    "single results require current unified execution evidence; use the archive for historical results"
                )
        return self
