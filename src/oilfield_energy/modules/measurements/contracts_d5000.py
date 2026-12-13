"""D5000 point definitions, input quality and observed PCC output."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from math import isfinite


class MeasurementDirection(str, Enum):
    """原始考核点有功方向到核心统一口径的转换。"""

    BUS_TO_LINE_POSITIVE = "bus_to_line_positive"
    LINE_TO_BUS_POSITIVE = "line_to_bus_positive"

    def raw_to_internal_import(self, raw_value: float) -> float:
        """转换成核心的 ``P_grid > 0`` 表示从线路/上级电网受电。"""
        value = float(raw_value)
        if self is MeasurementDirection.BUS_TO_LINE_POSITIVE:
            return -value
        return value


class ActivePowerUnit(str, Enum):
    W = "W"
    KW = "kW"
    MW = "MW"

    @property
    def to_mw(self) -> float:
        return {
            ActivePowerUnit.W: 1e-6,
            ActivePowerUnit.KW: 1e-3,
            ActivePowerUnit.MW: 1.0,
        }[self]


class D5000Quality(str, Enum):
    GOOD = "good"
    BAD = "bad"
    QUESTIONABLE = "questionable"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class D5000ActivePointDefinition:
    point_id: str
    unit: ActivePowerUnit
    engineering_multiplier: float
    direction: MeasurementDirection

    def __post_init__(self) -> None:
        if not self.point_id.strip():
            raise ValueError("point_id must be non-empty")
        if (
            not isfinite(self.engineering_multiplier)
            or self.engineering_multiplier <= 0.0
        ):
            raise ValueError("engineering_multiplier must be positive and finite")


@dataclass(frozen=True)
class D5000Measurement:
    point_id: str
    raw_value: float
    observed_at_utc: datetime
    quality: D5000Quality


@dataclass(frozen=True)
class NormalizedPccMeasurement:
    p_grid_import_mw: float | None
    valid: bool
    invalid_reasons: tuple[str, ...]
    point_id: str
    observed_at_utc: datetime


@dataclass(frozen=True)
class D5000CommandAcknowledgement:
    request_id: str
    point_id: str
    acknowledged_at_utc: datetime
    transport_accepted: bool
    execution_known: bool
    echoed_raw_value: float | None
