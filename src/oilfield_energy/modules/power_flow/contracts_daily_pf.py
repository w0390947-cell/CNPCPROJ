"""Declared line terminals and observed daily power-factor evidence."""

from datetime import date
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field


class ParallelCircuitMeter(BaseModel, frozen=True):
    """Physical circuit share of a common terminal with equal impedance angles."""

    model_config = ConfigDict(extra="forbid")
    equivalent_branch_id: str = Field(min_length=1)
    power_fraction: float = Field(gt=0, le=1, allow_inf_nan=False)


class DailyPowerFactorLine(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid")
    branch_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    station_bus: str = Field(min_length=1)
    parallel_meter: ParallelCircuitMeter | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def flow_branch_id(self) -> str:
        return self.parallel_meter.equivalent_branch_id if self.parallel_meter else self.branch_id


class DailyPowerFactorResult(BaseModel, frozen=True):
    day: date
    line: DailyPowerFactorLine
    energized: bool
    metered_minutes: int
    import_mwh: float
    export_mwh: float
    reactive_import_mvarh: float
    reactive_export_mvarh: float
    average_power_factor: float | None
    minimum_power_factor: float | None
    warning_minutes: int
    status: Literal[
        "passed", "violated", "incomplete", "no_exchange", "no_import", "open"
    ]


if TYPE_CHECKING:
    _DailyThreshold = float
else:
    # The wire contract accepts exactly 0.9. Python's static Literal excludes floats.
    _DailyThreshold = Literal[0.9]


class DailyPowerFactorAssessment(BaseModel, frozen=True):
    method: Literal["line-energy-absolute-reactive-v1"] = (
        "line-energy-absolute-reactive-v1"
    )
    threshold: _DailyThreshold = 0.9
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    pcc_warning_minutes: int
    rows: tuple[DailyPowerFactorResult, ...]
