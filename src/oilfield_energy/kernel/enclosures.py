"""Outward enclosures of exact arithmetic on declared binary floating inputs."""

from fractions import Fraction
from math import inf, isqrt, lcm, nextafter
from typing import Iterable

_SQRT_SCALE = 10**24
_SQRT_SCALE_SQUARED = _SQRT_SCALE**2


def sum_binary(values: Iterable[float]) -> Fraction:
    """Accumulate finite binary floats exactly before rounding either bound."""
    total = exponent = 0
    for value in values:
        numerator, denominator = value.as_integer_ratio()
        # Float denominators are powers of two, including for subnormals.
        shift = denominator.bit_length() - 1
        if shift > exponent:
            total <<= shift - exponent
            exponent = shift
        total += numerator << (exponent - shift)
    return Fraction(total, 1 << exponent)


def lower(value: Fraction) -> float:
    result = float(value)
    numerator, denominator = result.as_integer_ratio()
    if numerator * value.denominator > value.numerator * denominator:
        return nextafter(result, -inf)
    return result


def upper(value: Fraction) -> float:
    result = float(value)
    numerator, denominator = result.as_integer_ratio()
    if numerator * value.denominator < value.numerator * denominator:
        return nextafter(result, inf)
    return result


def sqrt_bounds(value: Fraction) -> tuple[Fraction, Fraction]:
    """Enclose a nonnegative square root with exact decimal rationals."""
    if value < 0:
        raise ValueError("negative squared magnitude")
    return _sqrt_ratio_bounds(value.numerator, value.denominator)


def _sqrt_ratio_bounds(numerator: int, denominator: int) -> tuple[Fraction, Fraction]:
    scaled = numerator * _SQRT_SCALE_SQUARED
    units = isqrt(scaled // denominator)
    low = Fraction(units, _SQRT_SCALE)
    if units * units * denominator == scaled:
        return low, low
    return low, Fraction(units + 1, _SQRT_SCALE)


def magnitude(real: Fraction, imag: Fraction) -> tuple[Fraction, Fraction]:
    denominator = lcm(real.denominator, imag.denominator)
    real_numerator = real.numerator * (denominator // real.denominator)
    imag_numerator = imag.numerator * (denominator // imag.denominator)
    return _sqrt_ratio_bounds(
        real_numerator * real_numerator + imag_numerator * imag_numerator,
        denominator * denominator,
    )


def affine_power_bounds(
    start: Fraction, rate: Fraction, offsets: range, ceiling: Fraction | None, *, upward: bool,
) -> tuple[float, ...]:
    """Round an affine segment clipped to [0, ceiling] exactly once per sample.

    Use a shared positive denominator for both coefficients and the ceiling.
    Clipping and comparison to the rounded float are exact integer operations.
    """
    if ceiling is not None and ceiling < 0:
        raise ValueError("negative power ceiling")
    denominator = lcm(start.denominator, rate.denominator, ceiling.denominator if ceiling is not None else 1)
    base = start.numerator * (denominator // start.denominator)
    slope = rate.numerator * (denominator // rate.denominator)
    cap = None if ceiling is None else ceiling.numerator * (denominator // ceiling.denominator)
    values: list[float] = []
    for offset in offsets:
        numerator = max(0, base + slope * offset)
        if cap is not None:
            numerator = min(numerator, cap)
        rounded = numerator / denominator
        n, d = rounded.as_integer_ratio()
        delta = n * denominator - numerator * d
        if upward and delta < 0:
            rounded = nextafter(rounded, inf)
        elif not upward and delta > 0:
            rounded = nextafter(rounded, -inf)
        values.append(rounded)
    return tuple(values)
