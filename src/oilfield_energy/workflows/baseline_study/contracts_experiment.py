# pyright: strict
"""Published information, faults and implemented experiment ablations."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.modules.resources.contracts import TubeCommand

Profile = Literal["full", "A1", "A2-E", "A2-N", "A2-EN"]


class ExperimentValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ForecastRelease(ExperimentValue):
    release_id: str = Field(min_length=1)
    minute: int = Field(ge=0)
    load_fraction: float = Field(ge=-0.025, le=0.025)


class ExperimentFault(ExperimentValue):
    kind: Literal["candidate_unavailable", "decision_timeout", "adverse_candidate"]
    start_minute: int = Field(ge=0)
    end_minute: int = Field(gt=0)
    commands: tuple[TubeCommand, ...] | None = None

    @model_validator(mode="after")
    def interval(self) -> "ExperimentFault":
        if self.end_minute <= self.start_minute:
            raise ValueError("empty fault interval")
        if self.kind != "adverse_candidate" and self.commands is not None:
            raise ValueError("only adverse candidate can carry explicit commands")
        return self


class TemporalPrefixFamily(ExperimentValue):
    """Nested finite family; all nonzero channel directions held or reversed."""

    version: Literal["temporal-prefix-family-v1"] = "temporal-prefix-family-v1"
    storage_fractions: tuple[float, ...] = (-0.1, 0.0, 0.1)
    renewable_fractions: tuple[float, ...] = (0.0, 0.5, 1.0)
    reactive_fractions: tuple[float, ...] = (-0.1, 0.0, 0.1)
    block_minutes: tuple[int, ...] = (1, 5)
    max_prefixes: int = Field(default=4096, ge=1, le=65536)

    @model_validator(mode="after")
    def grids(self) -> "TemporalPrefixFamily":
        for axis in (
            self.storage_fractions,
            self.renewable_fractions,
            self.reactive_fractions,
        ):
            if (
                not axis
                or tuple(sorted(set(axis))) != axis
                or 0 not in axis
                or any(abs(x) > 1 for x in axis)
            ):
                raise ValueError(
                    "ordered unique fraction grids including zero required"
                )
        if (
            min(self.renewable_fractions) < 0
            or not self.block_minutes
            or tuple(sorted(set(self.block_minutes))) != self.block_minutes
            or any(not 1 <= x <= 30 for x in self.block_minutes)
        ):
            raise ValueError("invalid renewable fractions or block lengths")
        return self


class ServiceRequest(ExperimentValue):
    call_id: str = Field(min_length=1)
    start_minute: int = Field(ge=0)
    requests_mw: tuple[tuple[float, ...], ...]
