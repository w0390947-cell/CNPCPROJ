"""Screen the available renewable MW from measurements at specified control times."""

from collections.abc import Callable

import numpy as np
from numpy.typing import NDArray

from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.studies.api import captured_renewable_observation_bounds
from oilfield_energy.modules.studies.contracts import SecondInputPolicy


def held_availability_limits(
    actual_mw: NDArray[np.float64],
    baseline_mw: float,
    capacity_mw: float,
    minute_second: int,
    policy: SecondInputPolicy,
) -> tuple[float, NDArray[np.float64], NDArray[np.float64]]:
    """Compare fixed, minute-opening, and knot-observation limits on the left grid.

    The minute starts at the declared clock. Subsequent updates use the first
    sample at or after a disturbance knot, with no values from the remainder
    of that control interval exposed to the construction.
    """
    stride = policy.step_seconds
    if actual_mw.shape != (60 // stride,):
        raise ValueError("availability screening requires the complete minute left grid")
    (firm_band,) = captured_renewable_observation_bounds(
        None, baseline_mw, capacity_mw, minute_second, 0, policy
    )
    firm = firm_band.low
    elapsed = 60 - stride
    opening = captured_renewable_observation_bounds(
        float(actual_mw[0]),
        baseline_mw,
        capacity_mw,
        minute_second,
        elapsed,
        policy,
    )
    once = np.asarray([max(firm, band.low) for band in opening], dtype=np.float64)
    every_knot = once.copy()
    correlation = policy.correlation_seconds
    updates = [
        index
        for index in range(1, len(once))
        if (minute_second + index * stride) // correlation
        != (minute_second + (index - 1) * stride) // correlation
    ]
    boundaries = [0, *updates, len(once)]
    for begin, stop in zip(boundaries[1:-1], boundaries[2:], strict=True):
        bounds = captured_renewable_observation_bounds(
            float(actual_mw[begin]),
            baseline_mw,
            capacity_mw,
            minute_second + begin * stride,
            (stop - begin - 1) * stride,
            policy,
        )
        every_knot[begin:stop] = [max(firm, band.low) for band in bounds]
    if np.any(actual_mw < firm) or np.any(actual_mw < once) or np.any(actual_mw < every_knot):
        raise ValueError("captured availability falsified one of the screened causal limits")
    return firm, once, every_knot


def knot_observation_floors(
    samples_mw: NDArray[np.float64],
    minute_second: int,
    policy: SecondInputPolicy,
    bounds: Callable[[float, int, int, tuple[int, float] | None], tuple[Interval, ...]],
    *,
    second_measurement_delay_seconds: int,
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Compare one and two measurements per knot interval on the billing grid."""
    stride = policy.step_seconds
    if (
        samples_mw.shape != (60 // stride,)
        or second_measurement_delay_seconds < stride
        or second_measurement_delay_seconds % stride
    ):
        raise ValueError("power floors require aligned left samples and measurement delay")
    clock = tuple(range(minute_second, minute_second + 60, stride))
    knots = tuple(second // policy.correlation_seconds for second in clock)
    boundaries = [0, *(i for i in range(1, len(knots)) if knots[i] != knots[i - 1]), len(knots)]
    single = np.empty_like(samples_mw)
    paired = np.empty_like(samples_mw)
    for begin, stop in zip(boundaries[:-1], boundaries[1:], strict=True):
        opening = float(samples_mw[begin])
        prior = (clock[begin], opening)
        one = bounds(opening, clock[begin], clock[stop - 1] - clock[begin], None)
        single[begin:stop] = [band.low for band in one]
        paired[begin:stop] = single[begin:stop]
        second = begin + second_measurement_delay_seconds // stride
        if second < stop:
            two = bounds(
                float(samples_mw[second]), clock[second], clock[stop - 1] - clock[second], prior
            )
            paired[second:stop] = np.maximum(single[second:stop], [band.low for band in two])
    if np.any(samples_mw < paired):
        raise ValueError("held captured input falsified a knot-observation floor")
    return single, paired
