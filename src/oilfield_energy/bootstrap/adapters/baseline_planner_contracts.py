"""Serializable configuration for the existing hierarchical research solvers."""

# pyright: strict
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal
from oilfield_energy.workflows.cluster_execution.contracts import ExecutionPolicy
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.baseline_study.contracts import StoragePrefixGrid
from oilfield_energy.workflows.baseline_study.contracts import (
    Profile,
    TemporalPrefixFamily,
)


class HierarchicalPlannerSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    policy: ExecutionPolicy
    planning_minutes: int = Field(default=5, ge=1, le=60)
    admm_iterations: int = Field(default=200, ge=4, le=1000)
    admm_absolute_tolerance: float = Field(default=0.002, gt=0)
    admm_relative_tolerance: float = Field(default=0.002, gt=0)
    candidate_budget_fraction: float = Field(default=0.5, gt=0, lt=1)
    profile: Profile = "full"
    required_reserves_mw: tuple[float, ...] = ()
    original_deadline_minute: int | None = Field(default=None, ge=0)
    coordination_ablation: Literal["full", "A3", "A4"] = "full"
    minute_reference_tracking: bool = False

    @model_validator(mode="after")
    def explicit_physics(self) -> "HierarchicalPlannerSettings":
        p = self.policy
        if p.horizon_minutes > 1440:
            raise ValueError(
                "this packaged candidate adapter is bounded to a one-day planning horizon"
            )
        if any(
            x is None
            for x in (
                p.dynamic_tracking,
                p.cluster_safety,
                p.storage_reserve,
                p.reserve_delivery,
                p.storage_reachability,
                p.reactive_planning,
                p.network_coordination,
            )
        ):
            raise ValueError(
                "hierarchical study requires explicit physical/planning policies"
            )
        if (
            p.second_inputs.load_fraction != 0
            or p.second_inputs.renewable_fraction != 0
        ):
            raise ValueError(
                "fair baseline currently requires minute-held external inputs"
            )
        return self


class PackagedStudyRecipe(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["packaged-baseline-input-v1", "packaged-baseline-input-v2"] = (
        "packaged-baseline-input-v1"
    )
    run_id: str = Field(min_length=1)
    seed: int = Field(default=10001, ge=0)
    source_start_minute: int = Field(default=0, ge=0)
    source_duration_minutes: int = Field(default=60, ge=15, le=2880)
    execution_minutes: int = Field(default=60, ge=1, le=1440)
    deadline_minute: int = Field(default=15, ge=1)
    low_energy: bool = False
    initial_wind_fraction: float = Field(default=0.5, ge=0, le=1)
    activation_slew_fraction_per_minute: float = Field(default=0.5, gt=0, le=1)
    decision_budget_seconds: float = Field(default=45, gt=0)
    evaluation_budget_seconds: float = Field(default=45, gt=0)
    initialization_budget_seconds: float = Field(default=3600, gt=0)
    planner: HierarchicalPlannerSettings
    library_grid: StoragePrefixGrid | None = None
    branch_ratings_mva: dict[str, dict[str, float]] = Field(default_factory=dict)
    cluster_import_limit_mw: float | None = Field(default=None, gt=0)
    temporal_family: TemporalPrefixFamily | None = None
    permit_unproven_initialization: bool = False
    hold_source_inputs: bool = False
    initial_commands: tuple[TubeCommand, ...] = ()
    source_model: Literal["packaged-day-v1", "paper-daily-v1"] = "packaged-day-v1"
    disturbance_model: Literal["firm-interpolation-v1", "nominal-ar1-v1"] = (
        "firm-interpolation-v1"
    )
    random_family: int = Field(default=0, ge=0)
    region_copies: int = Field(default=1, ge=1, le=8)
    heterogeneity_seed: int | None = Field(default=None, ge=0)
    execution_mode: Literal["quality", "deadline_discard"] = "quality"
    storage_prefix_strategy: Literal["cartesian", "axis-star"] = "cartesian"
    initial_energy_fraction: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def clocks(self) -> "PackagedStudyRecipe":
        if self.region_copies > 1 and self.initial_commands:
            raise ValueError(
                "scaled case requires the declared common initial-state recipe"
            )
        if self.version == "packaged-baseline-input-v1" and (
            self.source_model != "packaged-day-v1"
            or self.disturbance_model != "firm-interpolation-v1"
            or self.random_family != 0
            or self.region_copies != 1
            or self.heterogeneity_seed is not None
            or self.execution_mode != "quality"
            or self.storage_prefix_strategy != "cartesian"
            or self.initial_energy_fraction is not None
            or self.planner.coordination_ablation != "full"
            or self.planner.minute_reference_tracking
        ):
            raise ValueError(
                "extended paper controls require packaged-baseline-input-v2"
            )
        if self.library_grid is not None and self.temporal_family is not None:
            raise ValueError("choose one explicit common family")
        if (
            not self.deadline_minute
            <= self.execution_minutes
            <= self.source_duration_minutes
        ):
            raise ValueError(
                "execution must cover original deadline within declared source"
            )
        if (
            self.source_start_minute % 15
            or self.source_duration_minutes % 15
            or (
                self.source_model == "packaged-day-v1"
                and self.source_start_minute + self.source_duration_minutes > 1440
            )
        ):
            raise ValueError(
                "packaged source requires a contiguous quarter-hour daily window"
            )
        if self.source_model == "paper-daily-v1" and (
            self.source_duration_minutes
            < self.execution_minutes + self.planner.policy.horizon_minutes
        ):
            raise ValueError(
                "paper daily source must cover execution plus planning horizon"
            )
        delivery = self.planner.policy.reserve_delivery
        if (
            delivery is None
            or delivery.activation_slew_fraction_per_minute
            != self.activation_slew_fraction_per_minute
        ):
            raise ValueError("recipe and declared call product differ")
        return self
