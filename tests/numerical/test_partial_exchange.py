"""Check that a mixed receipt can be more adverse than either uniform mode."""

from fractions import Fraction as F
from itertools import product
from types import SimpleNamespace

import numpy as np
import pytest

from experiments.optimization_goal.audit_partial_exchange import (
    check_ramps,
    max_ramp,
    net_box,
    regional_choices,
)


def test_mixed_net_demand_covers_cancellation_and_binary_roundoff():
    loads = (0.0, 0.3, -0.25)
    indices = (1, 1, 2)
    old, new = (0.1, 0.2, -0.4), (0.2, 0.1, 0.2)
    box = net_box(len(loads), indices, loads, old, new)
    for injections in product(*zip(old, new, strict=True)):
        net = list(map(F, loads))
        for i, v in zip(indices, injections, strict=True):
            net[i] -= F(v)
        for value, limits in zip(net, box, strict=True):
            assert F(limits.low) <= value <= F(limits.high)
    assert box[1].low < -0.09 and box[1].high > 0.09
    with pytest.raises(ValueError):
        net_box(4, indices, loads, old, new)


def test_per_channel_worst_q_ramp_rules_out_unproven_mix():
    def path(q):
        return [SimpleNamespace(q_mvar=tuple(t * v / 60 for v in q)) for t in range(61)]

    a, b = path((1.0, 0.0)), path((0.0, -1.0))
    model = SimpleNamespace(aggregate_q_ramp_mvar=1.5)
    for p in (a, b):
        check_ramps(p, p, model, [(0, 60)])
    assert max_ramp(a, b, 0, 60) == 2
    with pytest.raises(ValueError, match="segment"):
        check_ramps(a, b, model, [(0, 60)])
    a[3] = SimpleNamespace(q_mvar=(0.5, 0.0))
    with pytest.raises(ValueError, match="second"):
        check_ramps(a, a, model, [(0, 60)])


def test_opposite_regional_changes_are_not_hidden_by_identical_totals():
    target = np.array([3.0, 0.0])
    points = [([1, 0], [2, 0]), ([2, 0], [1, 0]), ([0, 0], [0, 0])]
    saved = dict(original=[0, 0], revised=[0, 0])
    result = regional_choices(points, [0, 1], target, saved)
    assert result["combinations"] == 4 and result["within_both"] == 2
    assert result["max_absolute"] == [1, 0]
    with pytest.raises(ValueError, match="exchange mismatch"):
        regional_choices(points, [0], target, saved)
