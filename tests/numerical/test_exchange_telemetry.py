"""The late estimator only sees a trailing measurement window, including its final sample."""

from types import SimpleNamespace

import numpy as np
import pytest

from experiments.optimization_goal.holdout_late_exchange import (
    coefficients,
    history,
    telemetry,
)


@pytest.mark.parametrize("method", ["secant", "linear", "linear12", "linear24"])
def test_linear_trace_extrapolates_exactly_from_second_53(method):
    size = len(coefficients(method))
    samples = [
        SimpleNamespace(load_p_mw=(t / 20, 4.0), load_q_mvar=(-t / 50, 0.0))
        for t in range(54 - size, 54)
    ]
    p, q = history(samples, np.ones(size), method)
    np.testing.assert_allclose(p, (3, 4), atol=1e-12)
    np.testing.assert_allclose(q, (-1.2, 0), atol=1e-12)
    with pytest.raises(ValueError):
        history(samples + [samples[-1]], np.ones(size), method)
    with pytest.raises(ValueError):
        history(samples, np.ones(size - 1), method)


@pytest.mark.parametrize("k", [0, 122, 611, 1399])
def test_noise_does_not_change_the_event(k):
    a = telemetry(k, 7, "asynchronous")
    b = telemetry(k, 7, "noisy")
    c = telemetry(k, 7, "noisy")
    for x, y, z in zip(a, b, c, strict=True):
        assert x[:2] == y[:2] == z[:2]
        assert np.all(x[2] == 1.0)
        assert np.any(y[2] != 1.0)
        np.testing.assert_array_equal(y[2], z[2])
    assert not np.array_equal(b[0][2], b[-1][2])
