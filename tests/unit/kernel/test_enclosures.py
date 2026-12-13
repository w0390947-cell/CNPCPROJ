"""Check adjacent float bounds and the exact rational square-root grid."""

from fractions import Fraction
from math import inf, ldexp, nextafter
from random import Random

import pytest

from oilfield_energy.kernel.enclosures import affine_power_bounds, lower, magnitude, sqrt_bounds, sum_binary, upper


def test_affine_power_encloses_exact_clipped_fractions_at_every_offset() -> None:
    rng = Random(195)
    for i in range(96):
        base = Fraction(rng.randint(-23, 53), 17) if i else Fraction(1, 2**1075)
        slope = Fraction(rng.randrange(-47, 47), 127) if i else Fraction(1, 2**1074)
        cap = Fraction(rng.randint(0, 9), 7) if i % 3 else None
        offsets = range(i % 4, 61, (1, 5, 10)[i % 3])
        reference = [max(Fraction(0), base + k * slope) for k in offsets]
        if cap is not None:
            reference = [min(cap, value) for value in reference]
        for up, rounding in ((True, upper), (False, lower)):
            assert affine_power_bounds(base, slope, offsets, cap, upward=up) == tuple(map(rounding, reference))
    with pytest.raises(ValueError, match="negative"):
        affine_power_bounds(Fraction(0), Fraction(0), range(0), Fraction(-1), upward=False)


def test_binary_sum_preserves_cancellation_and_subnormals() -> None:
    tiny = nextafter(0.0, inf)
    huge = nextafter(inf, 0.0)
    assert sum_binary(()) == 0
    assert sum_binary((huge, huge, tiny, -huge, -huge, -0.0)) == Fraction(tiny)
    rng = Random(1729)
    for count in range(1, 65):
        row = [ldexp(rng.uniform(-1, 1), rng.randrange(-1074, 1024)) for _ in range(count)]
        expected = sum(map(Fraction, row), Fraction(0))
        assert sum_binary(iter(row)) == sum_binary(reversed(row)) == expected


@pytest.mark.parametrize("invalid", [inf, -inf, float("nan")])
def test_binary_sum_rejects_nonfinite_values(invalid: float) -> None:
    with pytest.raises((ValueError, OverflowError)):
        sum_binary((1.0, invalid))


@pytest.mark.parametrize(
    "value",
    (Fraction(0), Fraction(1, 10), Fraction(-1, 10), 1 + Fraction(1, 2**53), Fraction(1, 2**1075)),
)
def test_float_enclosure_uses_adjacent_representable_values(value: Fraction) -> None:
    lo, hi = lower(value), upper(value)
    assert Fraction(lo) <= value <= Fraction(hi)
    if lo != hi:
        assert nextafter(lo, inf) == hi


def test_sqrt_and_magnitude_preserve_exact_and_rounded_grid_values() -> None:
    assert sqrt_bounds(Fraction(9, 16)) == (Fraction(3, 4),) * 2
    assert magnitude(Fraction(-3, 8), Fraction(1, 2)) == (Fraction(5, 8),) * 2

    real, imag = Fraction(3, 7), Fraction(-5, 11)
    lo, hi = magnitude(real, imag)
    squared = real**2 + imag**2
    assert lo**2 < squared < hi**2
    assert hi - lo == Fraction(1, 10**24)
    assert sqrt_bounds(Fraction(1, 10**50)) == (Fraction(0), Fraction(1, 10**24))
