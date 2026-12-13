"""Per-terminal dispatch agreement and measured changes, with imports positive."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExchangeBounds(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    window_seconds: int = Field(gt=0, strict=True)
    minimum_import_mw: float
    maximum_import_mw: float
    rise_mw_per_min: float = Field(ge=0)
    fall_mw_per_min: float = Field(ge=0)
    source: str = Field(min_length=1)

    @model_validator(mode="after")
    def ordered(self) -> "ExchangeBounds":
        if self.maximum_import_mw < self.minimum_import_mw or not self.source.strip():
            raise ValueError("invalid exchange agreement")
        return self


class ExchangeSummary(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    start_second: int
    samples: int
    expected_samples: int
    window_seconds: int
    pairs: int
    limits: ExchangeBounds | None
    minimum_import_mw: float | None
    maximum_import_mw: float | None
    rise_mw_per_min: float | None
    fall_mw_per_min: float | None
    rise_end_second: int | None
    fall_end_second: int | None
    first_violation_second: int | None
    violating_samples: int
    status: Literal["incomplete", "unrated", "violated", "passed"]
