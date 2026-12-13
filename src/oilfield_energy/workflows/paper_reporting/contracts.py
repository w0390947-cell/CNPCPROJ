# pyright: strict
"""A trace keeps its own input and prepared comparison provenance."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from oilfield_energy.workflows.baseline_study.contracts import (
    StudyComparison,
    StudyInput,
    StudyResult,
)


class ComparisonTrace(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    study: StudyInput
    result: StudyResult
    comparison: StudyComparison


class HeatmapRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    version: Literal["paper-heatmap-request-v1"] = "paper-heatmap-request-v1"
    network_sha256: str
    variants: tuple[str, ...]
    deadlines: tuple[int, ...]
    total_reserve_mw: tuple[float, ...]
    seeds: tuple[int, ...]

    @model_validator(mode="after")
    def axes(self) -> "HeatmapRequest":
        if any(
            not axis or len(set(axis)) != len(axis)
            for axis in (
                self.variants,
                self.deadlines,
                self.total_reserve_mw,
                self.seeds,
            )
        ):
            raise ValueError(
                "explicit nonempty distinct grid axes and seed coverage required"
            )
        if any(v < 0 for v in self.deadlines) or any(
            v <= 0 for v in self.total_reserve_mw
        ):
            raise ValueError("invalid heatmap product or deadline")
        return self
