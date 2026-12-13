"""Active-power reachability for forming feeder reserve candidates."""

from fractions import Fraction
from math import inf

from oilfield_energy.kernel.enclosures import lower

from ..contracts_device import TubeResource

_COMMAND_RAMP_FRACTION = Fraction("0.98")


def total_power_before_braking(
    resources: tuple[TubeResource, ...], next_limit_mw: float
) -> float:
    """Conservatively invert a single minute of downward renewable movement.

    Given only a total opening power, consider the least favorable allocation
    across the resources. On [0, cap], a line through zero and the maximum
    retained power at cap bounds the retained power after strongest braking.
    The worst allocation fills resources with the highest retained fraction
    first. An infinite result adds no limit beyond installed availability.
    AC viability, Q capability and the continuation are checked later.
    """
    if next_limit_mw < 0:
        return next_limit_mw
    segments: list[tuple[Fraction, Fraction]] = []
    for resource in resources:
        if resource.p.low != 0 or resource.kind not in ("wind", "pv"):
            raise ValueError("feeder braking requires zero-minimum renewable powers")
        capacity = Fraction(resource.p.high)
        if capacity:
            decrease = min(
                Fraction(resource.alpha_p) * capacity,
                _COMMAND_RAMP_FRACTION * Fraction(resource.ramp_p_mw),
            )
            segments.append((1 - decrease / capacity, capacity))
    available = Fraction(next_limit_mw)
    opening = Fraction(0)
    for retained, capacity in sorted(segments, reverse=True):
        maximum = retained * capacity
        if maximum > available:
            return lower(opening + available / retained)
        opening += capacity
        available -= maximum
    return inf
