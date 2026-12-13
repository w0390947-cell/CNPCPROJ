# pyright: strict
"""Explicit scalar recovery benchmark, distinct from Hu's full network model."""

from hashlib import sha256
from typing import Literal

from pydantic import Field, model_validator

from .contracts_safcf import EnergySoftBounds, PiecewiseFutureCost, SAFCFValue


class SAFCFRecoveryModel(SAFCFValue):
    energy_min_mwh: float = Field(ge=0)
    energy_max_mwh: float = Field(gt=0)
    terminal_energy_mwh: float
    charge_limit_mw: float = Field(gt=0)
    discharge_limit_mw: float = Field(gt=0)
    eta_charge: float = Field(gt=0, le=1)
    eta_discharge: float = Field(gt=0, le=1)
    step_hours: float = Field(gt=0)
    planned_increments_mwh: tuple[float, ...]

    @model_validator(mode="after")
    def supported(self) -> "SAFCFRecoveryModel":
        if (
            not self.energy_min_mwh <= self.terminal_energy_mwh <= self.energy_max_mwh
            or self.energy_min_mwh >= self.energy_max_mwh
            or not self.planned_increments_mwh
        ):
            raise ValueError("invalid recovery energy bounds/plan")
        return self


class SAFCFPriceScenario(SAFCFValue):
    seed: int
    prices_cny_per_mwh: tuple[float, ...]

    @model_validator(mode="after")
    def prices(self) -> "SAFCFPriceScenario":
        if not self.prices_cny_per_mwh or any(p < 0 for p in self.prices_cny_per_mwh):
            raise ValueError("scalar convex recovery requires nonnegative prices")
        return self


class SAFCFRecoveryTraining(SAFCFValue):
    model: Literal["scalar-recovery-grid-training-adapted-v1"] = (
        "scalar-recovery-grid-training-adapted-v1"
    )
    physical: SAFCFRecoveryModel
    seeds: tuple[int, ...]
    sample_sha256: str
    future_costs: tuple[PiecewiseFutureCost, ...]
    grid_points: int = Field(ge=2, le=100)

    @model_validator(mode="after")
    def axes(self) -> "SAFCFRecoveryTraining":
        if (
            not self.seeds
            or len(set(self.seeds)) != len(self.seeds)
            or any(not 20001 <= s <= 20600 for s in self.seeds)
            or len(self.future_costs) != len(self.physical.planned_increments_mwh)
        ):
            raise ValueError("frozen training seed/temporal axes differ")
        return self


class SAFCFRecoverySettings(SAFCFValue):
    band: Literal["original-point", "reachable-adapted"]
    policy: Literal["safcf", "online-only", "offline-only", "myopic", "mpc"] = "safcf"
    offline_weight: float = Field(default=0.5, ge=0, le=1)
    scenario_count: int = Field(default=5, ge=1, le=100)
    online_grid_points: int = Field(default=5, ge=2, le=100)
    online_update_steps: int = Field(default=12, ge=1)
    temperature_cny_per_mwh: float = Field(default=20, gt=0)


class SAFCFRecoveryStep(SAFCFValue):
    index: int
    energy_before_mwh: float
    energy_after_mwh: float
    storage_output_mw: float
    status: Literal["optimal", "infeasible", "unknown"]
    cost_cny: float
    scenario_weights: tuple[float, ...]
    forecast_publication_step: int
    reason: str = ""
    elapsed_seconds: float | None = Field(default=None, ge=0)


class SAFCFRecoveryResult(SAFCFValue):
    model: Literal["scalar-safcf-recovery-adapted-v1"] = (
        "scalar-safcf-recovery-adapted-v1"
    )
    settings: SAFCFRecoverySettings
    seed: int
    training_sha256: str
    input_sha256: str
    bounds: EnergySoftBounds
    steps: tuple[SAFCFRecoveryStep, ...]
    complete: bool
    terminal_error_mwh: float
    total_cost_cny: float
    original_network_reproduction: Literal[False] = False


class SAFCFWeightScore(SAFCFValue):
    weight: float
    failed_runs: int
    total_recorded_cost_cny: float
    result_sha256: tuple[str, ...]


class SAFCFWeightValidation(SAFCFValue):
    model: Literal["safcf-validation-weight-selection-v1"] = (
        "safcf-validation-weight-selection-v1"
    )
    seeds: tuple[int, ...]
    training_sha256: str
    scores: tuple[SAFCFWeightScore, ...]
    selected_weight: float
    settings: SAFCFRecoverySettings
    forecast_sha256: str = ""
    selection_rule: Literal[
        "fewest_failed_then_lowest_total_cost_then_lowest_weight"
    ] = "fewest_failed_then_lowest_total_cost_then_lowest_weight"

    @model_validator(mode="after")
    def selection(self) -> "SAFCFWeightValidation":
        if (
            not self.seeds
            or len(set(self.seeds)) != len(self.seeds)
            or any(not 1001 <= s <= 1100 for s in self.seeds)
            or not self.scores
        ):
            raise ValueError("invalid held-out validation seeds/scores")
        if any(
            not 0 <= s.failed_runs <= len(self.seeds)
            or len(s.result_sha256) != len(self.seeds)
            for s in self.scores
        ):
            raise ValueError("validation score sample counts differ")
        best = min(
            self.scores,
            key=lambda s: (s.failed_runs, s.total_recorded_cost_cny, s.weight),
        )
        if self.selected_weight != best.weight:
            raise ValueError(
                "selected weight does not follow the declared validation rule"
            )
        return self


class SAFCFPriceForecastSettings(SAFCFValue):
    model: Literal["nonnegative-arima100-cls-adapted-v1"] = (
        "nonnegative-arima100-cls-adapted-v1"
    )
    history_steps: int = Field(default=288, ge=3)
    maximum_abs_ar: float = Field(default=0.98, gt=0, lt=1)


class SAFCFTrainingRequest(SAFCFValue):
    physical: SAFCFRecoveryModel
    samples: tuple[SAFCFPriceScenario, ...]
    grid_points: int = Field(default=9, ge=2, le=100)


class SAFCFRunRequest(SAFCFValue):
    training: SAFCFRecoveryTraining
    actual: SAFCFPriceScenario
    initial_energy_mwh: float
    history_prices: tuple[float, ...]
    settings: SAFCFRecoverySettings
    forecast: SAFCFPriceForecastSettings = Field(
        default_factory=SAFCFPriceForecastSettings
    )
    validation: SAFCFWeightValidation | None = None

    @model_validator(mode="after")
    def held_out_weight(self) -> "SAFCFRunRequest":
        if self.settings.policy == "safcf" and 10001 <= self.actual.seed <= 10030:
            evidence = self.validation
            if (
                evidence is None
                or evidence.training_sha256
                != sha256(self.training.model_dump_json().encode()).hexdigest()
                or evidence.forecast_sha256
                != sha256(self.forecast.model_dump_json().encode()).hexdigest()
            ):
                raise ValueError(
                    "held-out SAFCF run requires validation tied to its frozen training"
                )
            if (
                evidence.settings.model_copy(
                    update={
                        "offline_weight": evidence.selected_weight,
                        "policy": "safcf",
                    }
                )
                != self.settings
            ):
                raise ValueError(
                    "held-out SAFCF settings differ from validated weight/configuration"
                )
        return self


class SAFCFValidationRequest(SAFCFValue):
    training: SAFCFRecoveryTraining
    samples: tuple[SAFCFPriceScenario, ...]
    initial_energy_mwh: float
    history_prices: tuple[float, ...]
    settings: SAFCFRecoverySettings
    weights: tuple[float, ...] = (0, 0.25, 0.5, 0.75, 1)
    forecast: SAFCFPriceForecastSettings = Field(
        default_factory=SAFCFPriceForecastSettings
    )
