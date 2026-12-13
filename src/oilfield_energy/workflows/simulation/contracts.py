"""Validated simulation requests, stored request snapshots and progress events."""

from __future__ import annotations

from enum import Enum
from typing import Annotated, ClassVar, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from oilfield_energy.modules.dispatch.contracts import (
    MAX_SOLVE_BUDGET_SECONDS,
    ComputationQualityPolicy,
    SingleEconomicObjective,
)
from oilfield_energy.modules.studies.api import validate_scenario_events
from oilfield_energy.modules.studies.contracts import (
    PACKAGED_REGIONS,
    DisturbanceSettings,
    PackagedRegion,
    Patent2Scenario,
    RegionId,
    SamplingStepSeconds,
    ScenarioEvent,
    ScenarioEventRecord,
)
from oilfield_energy.workflows.cluster_execution.contracts import RollingProgress
from oilfield_energy.workflows.single_execution.contracts import (
    SingleBoundaryRequest,
    SingleResearchPolicy,
)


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
    single_objective: SingleEconomicObjective | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    single_solve_seconds: (
        tuple[SolveBudgetSeconds, SolveBudgetSeconds, SolveBudgetSeconds] | None
    ) = Field(
        default=None,
        description="Three strictly increasing time limits in seconds for single-microgrid optimization.",
        exclude_if=lambda value: value is None,
    )

    @field_validator("single_solve_seconds")
    @classmethod
    def validate_single_solve_seconds(
        cls, value: tuple[float, float, float] | None
    ) -> tuple[float, float, float] | None:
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
    disturbance: DisturbanceSettings | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    regional_plan_workers: int | None = Field(
        default=None, strict=True, ge=1, le=3, exclude_if=lambda value: value is None
    )
    steps: int = Field(default=8, ge=1, le=288)
    storage_enabled: bool = True
    solver: SolverOptions = Field(default_factory=SolverOptions)
    admm_max_iterations: int = Field(default=220, ge=4, le=1000)
    single_boundary: SingleBoundaryRequest | None = None
    single_research: SingleResearchPolicy | None = None


class SimulationRequestRecord(_SimulationRequestOptions):
    """Recorded inputs, including historical combinations no longer executable."""

    scenario_type: RecordedScenarioType = ScenarioType.SINGLE_MICROGRID
    communication_loss_probability: float | None = Field(
        default=None, ge=0.0, le=1.0, exclude_if=lambda value: value is None
    )
    communication_max_delay_iterations: int | None = Field(
        default=None, ge=0, le=20, exclude_if=lambda value: value is None
    )
    communication_outage_region: Literal["SC", "YA_B", "YA_C"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    communication_outage_start_iteration: int | None = Field(
        default=None, ge=1, le=1000, exclude_if=lambda value: value is None
    )
    communication_outage_end_iteration: int | None = Field(
        default=None, ge=1, le=1000, exclude_if=lambda value: value is None
    )
    events: list[ScenarioEventRecord] = Field(
        default_factory=list[ScenarioEventRecord], max_length=20
    )


class ResearchSimulationRequest(_SimulationRequestOptions):
    """Executable request; validated separately from stored historical evidence."""

    scenario_type: ScenarioType = ScenarioType.SINGLE_MICROGRID
    events: list[ScenarioEvent] = Field(default_factory=list[ScenarioEvent], max_length=20)
    cluster_event_regions: ClassVar[tuple[str, ...] | None] = None

    @model_validator(mode="before")
    @classmethod
    def read_legacy_defaults(cls, data: object) -> object:
        """Normal frozen runs used to serialize communication settings they did not use."""
        if not isinstance(data, dict):
            return data
        legacy_defaults: dict[object, tuple[object, ...]] = {
            "communication_loss_probability": (0.05, 0.0),
            "communication_max_delay_iterations": (2, 0),
            "communication_outage_region": ("YA_B",),
            "communication_outage_start_iteration": (12,),
            "communication_outage_end_iteration": (22,),
        }
        return {
            key: value
            for key, value in cast(dict[object, object], data).items()
            if value not in legacy_defaults.get(key, ())
        }

    def validate_joint_formulation(self) -> None:
        if self.steps < 4:
            raise ValueError(
                "cluster scenarios require at least four time steps for joint planning"
            )
        if self.solver.formulation is not SolverFormulation.MISOCP:
            raise ValueError("多设备联合规划使用 MISOCP，所选求解模型不适用")

    @model_validator(mode="after")
    def validate_scenario_options(self) -> "ResearchSimulationRequest":
        if (
            self.solver.single_solve_seconds is not None
            and self.scenario_type is not ScenarioType.SINGLE_MICROGRID
        ):
            raise ValueError("单微网分级预算仅适用于单微网优化")
        if (
            self.solver.single_objective is not None
            and self.scenario_type is not ScenarioType.SINGLE_MICROGRID
        ):
            raise ValueError("单微网经济目标仅适用于单微网优化")
        if self.patent2_case is not None and (
            self.scenario_type is not ScenarioType.CLUSTER_COORDINATION
            or self.steps != 4
            or self.sample_step_seconds != 1
            or not self.storage_enabled
            or self.events
            or self.admm_max_iterations != 1000
            or self.solver.time_limit_seconds != 60
            or self.disturbance not in (None, DisturbanceSettings())
            or self.regional_plan_workers not in (None, 3)
            or self.solver.quality_policy is not None
            or self.solver.formulation is not SolverFormulation.MISOCP
        ):
            raise ValueError(
                "patent2 example requires the fixed 60-minute study and declared solver settings"
            )
        if (
            self.scenario_type is ScenarioType.SINGLE_MICROGRID
            and self.solver.formulation is not SolverFormulation.MISOCP
        ):
            raise ValueError("single-microgrid execution requires the unified MISOCP algorithm")
        if (
            self.regional_plan_workers is not None
            and self.scenario_type is ScenarioType.SINGLE_MICROGRID
        ):
            raise ValueError("regional planning parallelism requires a cluster")
        if (
            self.single_research is not None
            and self.scenario_type is not ScenarioType.SINGLE_MICROGRID
        ):
            raise ValueError("single research assumptions require a single-microgrid scenario")
        if self.single_boundary is not None and (
            self.scenario_type is not ScenarioType.SINGLE_MICROGRID
            or self.solver.formulation is not SolverFormulation.MISOCP
            or self.events
        ):
            raise ValueError(
                "single boundary requires single MISOCP with fixed topology and authority; events need a new certified domain"
            )
        if self.solver.quality_policy is not None and (
            self.solver.formulation is not SolverFormulation.MISOCP
        ):
            raise ValueError("quality-first policy requires a MISOCP single or cluster scenario")
        validate_scenario_events(
            self.scenario_type.value,
            self.region,
            self.events,
            available_regions=(self.region,)
            if self.scenario_type is ScenarioType.SINGLE_MICROGRID
            else self.cluster_event_regions,
        )
        if (
            self.cluster_event_regions is not None
            and self.scenario_type is ScenarioType.CLUSTER_COORDINATION
            and self.steps < 4
        ):
            raise ValueError("cluster scenarios require at least four time steps")
        return self


class SimulationRequest(ResearchSimulationRequest):
    """Requests without a frozen research input select a packaged region."""

    # Pydantic enforces the packaged subset and exports it as the existing enum.
    region: PackagedRegion = "SC"  # pyright: ignore[reportIncompatibleVariableOverride]
    cluster_event_regions = PACKAGED_REGIONS


class ProgressUpdate(ContractModel):
    stage: SimulationStage
    label: str
    sequence: int = Field(ge=1)
    total_stages: int = Field(default=6, ge=1)
    rolling: RollingProgress | None = None
