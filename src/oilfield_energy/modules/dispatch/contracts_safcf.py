# pyright: strict
"""SAFCF mechanism contracts; original and repaired envelopes are distinct."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SAFCFValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class EnergySoftBounds(SAFCFValue):
    model: Literal["hu-original-equations-v1", "reachable-terminal-band-adapted-v1"]
    lower_mwh: tuple[float, ...]
    upper_mwh: tuple[float, ...]
    degenerate_nodes: tuple[int, ...]
    infeasible_nodes: tuple[int, ...]


class FutureCostCut(SAFCFValue):
    intercept_cny: float
    slope_cny_per_mwh: float


class PiecewiseFutureCost(SAFCFValue):
    knots_mwh: tuple[float, ...]
    costs_cny: tuple[float, ...]
    slope_tolerance_cny_per_mwh: float = Field(default=1e-6, ge=0)

    @model_validator(mode="after")
    def convex(self) -> "PiecewiseFutureCost":
        x, y = self.knots_mwh, self.costs_cny
        if len(x) < 2 or len(y) != len(x) or tuple(sorted(set(x))) != x:
            raise ValueError("ordered unique PLF knots and matching costs required")
        slopes = tuple(
            (b - a) / (v - u)
            for a, b, u, v in zip(y[:-1], y[1:], x[:-1], x[1:], strict=True)
        )
        if any(
            b < a - self.slope_tolerance_cny_per_mwh
            for a, b in zip(slopes[:-1], slopes[1:], strict=True)
        ):
            raise ValueError("future-cost PLF must be convex")
        return self


class StorageRecourse(SAFCFValue):
    prices_cny_per_mwh: tuple[float, ...]
    lower_energy_mwh: tuple[float, ...]
    upper_energy_mwh: tuple[float, ...]
    charge_limit_mw: float = Field(gt=0)
    discharge_limit_mw: float = Field(gt=0)
    eta_charge: float = Field(gt=0, le=1)
    eta_discharge: float = Field(gt=0, le=1)
    step_hours: float = Field(gt=0)

    @model_validator(mode="after")
    def axes(self) -> "StorageRecourse":
        n = len(self.prices_cny_per_mwh)
        if (
            not n
            or len(self.lower_energy_mwh) != n + 1
            or len(self.upper_energy_mwh) != n + 1
        ):
            raise ValueError("recourse energy nodes must bracket every price period")
        if any(p < 0 for p in self.prices_cny_per_mwh):
            raise ValueError(
                "this convex charge/discharge relaxation requires nonnegative prices"
            )
        if any(
            a > b
            for a, b in zip(self.lower_energy_mwh, self.upper_energy_mwh, strict=True)
        ):
            raise ValueError("empty recourse energy band")
        return self


class RecourseEstimate(SAFCFValue):
    status: Literal["optimal", "infeasible", "unknown"]
    energy_mwh: float
    cost_cny: float | None = None
    marginal_cny_per_mwh: float | None = None
    first_next_energy_mwh: float | None = None


class SAFCFTraining(SAFCFValue):
    model: Literal["safcf-grid-recourse-training-adapted-v1"] = (
        "safcf-grid-recourse-training-adapted-v1"
    )
    seeds: tuple[int, ...]
    future_cost: PiecewiseFutureCost
    training_estimates: int = Field(ge=0)


class SAFCFDecisionInput(SAFCFValue):
    """Scalar ideal-storage adaptation; energy bounds refer to the next node."""

    energy_mwh: float
    next_lower_mwh: float
    next_upper_mwh: float
    charge_limit_mw: float = Field(gt=0)
    discharge_limit_mw: float = Field(gt=0)
    eta_charge: float = Field(gt=0, le=1)
    eta_discharge: float = Field(gt=0, le=1)
    step_hours: float = Field(gt=0)
    observed_price_cny_per_mwh: float = Field(ge=0)
    online_cuts: tuple[FutureCostCut, ...]
    offline: PiecewiseFutureCost
    offline_weight: float = Field(ge=0, le=1)


class SAFCFDecision(SAFCFValue):
    model: Literal["safcf-scalar-plf-dispatch-adapted-v1"] = (
        "safcf-scalar-plf-dispatch-adapted-v1"
    )
    status: Literal["optimal", "infeasible"]
    next_energy_mwh: float | None = None
    storage_output_mw: float | None = None
    immediate_cost_cny: float | None = None
    future_cost_cny: float | None = None
    objective_cny: float | None = None
    reason: str = ""
