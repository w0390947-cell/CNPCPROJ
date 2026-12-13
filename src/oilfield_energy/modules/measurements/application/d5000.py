"""Normalize a declared D5000 point with explicit time, scale and direction."""

from datetime import datetime, timezone
from math import isfinite

from ..contracts_d5000 import (
    D5000ActivePointDefinition,
    D5000Measurement,
    D5000Quality,
    NormalizedPccMeasurement,
)


def _finite_reading(value: object) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    try:
        reading = float(value)
    except OverflowError:
        return None
    return reading if isfinite(reading) else None


class D5000PccAdapter:
    def __init__(
        self,
        definition: D5000ActivePointDefinition,
        *,
        stale_after_seconds: float,
        future_clock_skew_seconds: float,
    ) -> None:
        if not isfinite(stale_after_seconds) or stale_after_seconds <= 0.0:
            raise ValueError("stale_after_seconds must be positive and finite")
        if not isfinite(future_clock_skew_seconds) or future_clock_skew_seconds < 0.0:
            raise ValueError("future_clock_skew_seconds must be nonnegative and finite")
        self.definition = definition
        self.stale_after_seconds = float(stale_after_seconds)
        self.future_clock_skew_seconds = float(future_clock_skew_seconds)

    def normalize(
        self,
        measurement: D5000Measurement,
        *,
        decision_at_utc: datetime,
    ) -> NormalizedPccMeasurement:
        reasons: list[str] = []
        if decision_at_utc.tzinfo is None or measurement.observed_at_utc.tzinfo is None:
            reasons.append("TIMESTAMP_NOT_TIMEZONE_AWARE")
        else:
            decision = decision_at_utc.astimezone(timezone.utc)
            observed = measurement.observed_at_utc.astimezone(timezone.utc)
            age_seconds = (decision - observed).total_seconds()
            if age_seconds < -self.future_clock_skew_seconds:
                reasons.append("TIMESTAMP_FROM_FUTURE")
            if age_seconds > self.stale_after_seconds:
                reasons.append("TELEMETRY_STALE")
        if measurement.point_id != self.definition.point_id:
            reasons.append("POINT_ID_MISMATCH")
        if measurement.quality is not D5000Quality.GOOD:
            reasons.append("QUALITY_NOT_GOOD")
        raw_value = _finite_reading(measurement.raw_value)
        if raw_value is None:
            reasons.append("VALUE_NOT_FINITE")
        import_mw = None
        if raw_value is not None and not reasons:
            engineering_value = raw_value * self.definition.engineering_multiplier
            raw_mw = engineering_value * self.definition.unit.to_mw
            if isfinite(raw_mw):
                import_mw = self.definition.direction.raw_to_internal_import(raw_mw)
            else:
                reasons.append("ENGINEERING_VALUE_NOT_FINITE")
        return NormalizedPccMeasurement(
            import_mw,
            not reasons,
            tuple(reasons),
            measurement.point_id,
            measurement.observed_at_utc,
        )
