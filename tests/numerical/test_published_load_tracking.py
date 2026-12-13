"""Rolling forecasts use only the observation prefix and one issued future value."""

from types import SimpleNamespace

import numpy as np
import pytest

from experiments.optimization_goal.issued_load_schedule import expected_load
from experiments.optimization_goal.published_load_tracking import fit


def test_opening_schedule_respects_each_region_clock_and_final_hold():
    def port(step):
        return SimpleNamespace(
            inputs=SimpleNamespace(
                step_minutes=step, p_load_mw=((2, 3), (3, 6)), q_load_mvar=((1,), (-1,))
            )
        )

    regions = (port(10), port(20))
    assert expected_load(regions, 5) == [[7.0, 0.0], [6.0, 0.5]]
    assert expected_load(regions, 5, held=True) == [[5.0, 1.0], [5.0, 1.0]]
    assert expected_load(regions, 15) == [[9.0, -1.0], [8.0, -0.5]]
    with pytest.raises(ValueError):
        expected_load(regions, 20)


def test_rolling_training_axes_and_no_cross_region_leakage():
    rng = np.random.default_rng(20261212)
    issued = rng.normal(size=(90, 3, 2))
    actual = issued[:-1] + 2
    forecast = fit(actual, issued)
    assert np.array_equal(forecast, fit(actual[-63:], issued[-64:]))
    assert np.array_equal(forecast[:1], fit(actual[:, :1], issued[:, :1]))
    assert np.linalg.norm(forecast - (issued[-1] - issued[-2])) < np.linalg.norm(
        issued[-1] - issued[-2]
    )


def test_persistent_load_and_missing_or_extra_forecast():
    measured = np.ones((30, 2, 2))
    assert not fit(measured, np.ones((31, 2, 2))).any()
    for length in (30, 32):
        with pytest.raises(ValueError):
            fit(measured, np.ones((length, 2, 2)))
    measured[-1, 0, 0] = np.nan
    with pytest.raises(ValueError):
        fit(measured, np.ones((31, 2, 2)))
