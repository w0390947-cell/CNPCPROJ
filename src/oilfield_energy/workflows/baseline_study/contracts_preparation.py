# pyright: strict
"""Versioned paper preparation controls, without changing archived v3 inputs."""

from typing import Literal

from pydantic import Field, model_validator

from .contracts_catalog import ScenarioSpec, ServiceFamily
from .contracts_experiment import ExperimentValue, Profile


class PaperPreparation(ExperimentValue):
    version: Literal["paper-preparation-v1"] = "paper-preparation-v1"
    scenario: ScenarioSpec
    seed: int = Field(default=10001, ge=0)
    profile: Profile = "full"
    coordination_ablation: Literal["full", "A3", "A4"] = "full"
    source_model: Literal["packaged-day-v1", "paper-daily-v1"] = "paper-daily-v1"
    reserve_scale: float = Field(default=1, gt=0)
    region_copies: int = Field(default=1, ge=1, le=8)
    heterogeneity_seed: int | None = Field(default=None, ge=0)
    execution_mode: Literal["quality", "deadline_discard"] = "quality"
    storage_prefix_strategy: Literal["cartesian", "axis-star"] = "cartesian"
    initial_energy_fraction: float | None = Field(default=None, ge=0, le=1)
    random_family: int = Field(ge=1)
    decision_budget_seconds: float = Field(default=3600, gt=0, le=3600)
    request_family: ServiceFamily = "positive"
    opposite_requests: bool = False
    second_request_minute: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def service_options(self) -> "PaperPreparation":
        if self.scenario.experiment != "E5" and (
            self.request_family != "positive"
            or self.opposite_requests
            or self.second_request_minute is not None
        ):
            raise ValueError("service request options require E5")
        if self.scenario.experiment == "E5" and self.region_copies != 1:
            raise ValueError("E5 standby matrix uses the original three regions")
        return self
