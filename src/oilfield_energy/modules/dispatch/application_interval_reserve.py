"""Project synchronous minute load changes onto the planning PCC inequalities."""

from collections.abc import Sequence
from math import acos, tan

from .contracts_hourly import IntervalNetworkReserve, LoadDeviation


def forecast_pcc_reserve(
    regions: Sequence[Sequence[LoadDeviation]],
    minimum_pf: float,
) -> IntervalNetworkReserve:
    """Combine regions at the same minute before taking directional extrema.

    Fixed dispatch cancels in the change of net demand. These projections
    omit changes in network losses and never substitute for AC certification.
    """
    slope = tan(acos(minimum_pf))
    p_down = p_up = positive = negative = 0.0
    for minute in zip(*regions, strict=True):
        p_low = sum(d.p_low_mw for d in minute)
        p_down = max(p_down, -p_low)
        p_up = max(p_up, sum(d.p_high_mw for d in minute))
        positive = max(positive, sum(d.q_high_mvar for d in minute) - slope * p_low)
        negative = max(negative, -sum(d.q_low_mvar for d in minute) - slope * p_low)
    return IntervalNetworkReserve(p_down, p_up, positive, negative)
