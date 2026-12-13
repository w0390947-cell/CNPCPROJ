# pyright: strict
"""Interval error arithmetic; no tolerance widening or midpoint pass decisions."""

from fractions import Fraction as F
from math import inf, nextafter, sqrt

from oilfield_energy.kernel.enclosures import lower, upper

from .contracts_service_metrics import DeliveryVerdict, ErrorRange, ServiceErrorSummary


def absolute_bounds(error: ErrorRange) -> tuple[F, F]:
    a, b = F(error.low), F(error.high)
    return (F(0) if a <= 0 <= b else min(abs(a), abs(b)), max(abs(a), abs(b)))


def relative_absolute(
    error: ErrorRange | None, amplitude: float | F
) -> ErrorRange | None:
    if error is None or amplitude == 0:
        return None
    low, high = absolute_bounds(error)
    return ErrorRange(low=lower(low / F(amplitude)), high=upper(high / F(amplitude)))


def combine(verdicts: tuple[DeliveryVerdict, ...]) -> DeliveryVerdict:
    active = tuple(v for v in verdicts if v != "not_applicable")
    if "failed" in active:
        return "failed"
    if not active:
        return "not_applicable"
    return "unknown" if "unknown" in active else "passed"


def error_verdict(
    errors: tuple[ErrorRange | None, ...], amplitude: float | F, threshold: float
) -> DeliveryVerdict:
    if amplitude == 0:
        return "not_applicable"
    bound = F(amplitude) * F(threshold)
    states: list[DeliveryVerdict] = []
    for error in errors:
        if error is None:
            states.append("unknown")
        else:
            low, high = absolute_bounds(error)
            states.append(
                "passed" if high <= bound else "failed" if low > bound else "unknown"
            )
    return combine(tuple(states)) if states else "unknown"


def summarize_errors(
    errors: tuple[ErrorRange | None, ...], amplitude: float | F
) -> ServiceErrorSummary:
    values = tuple(absolute_bounds(e) for e in errors if e is not None)
    maximum = (
        ErrorRange(
            low=lower(max(x for x, _ in values)), high=upper(max(y for _, y in values))
        )
        if values
        else None
    )
    rms = (
        ErrorRange(
            low=max(
                0.0,
                nextafter(
                    sqrt(lower(sum((x * x for x, _ in values), F(0)) / len(values))),
                    -inf,
                ),
            ),
            high=nextafter(
                sqrt(upper(sum((y * y for _, y in values), F(0)) / len(values))), inf
            ),
        )
        if values
        else None
    )

    def normalized(value: ErrorRange | None) -> ErrorRange | None:
        return (
            ErrorRange(
                low=lower(F(value.low) / F(amplitude)),
                high=upper(F(value.high) / F(amplitude)),
            )
            if value is not None and amplitude > 0
            else None
        )

    return ServiceErrorSummary(
        amplitude_mw=float(amplitude),
        expected_nodes=len(errors),
        observed_nodes=len(values),
        missing_nodes=len(errors) - len(values),
        max_absolute_mw=maximum,
        rmse_mw=rms,
        max_absolute_relative=normalized(maximum),
        rmse_relative=normalized(rms),
    )
