"""Conservative classifications for a passive leaf, with both endpoint powers."""

import pytest

from experiments.optimization_goal.audit_passive_terminals import classify


@pytest.mark.parametrize(
    ("p0", "p1", "q0", "q1", "shunt", "expected"),
    [
        (0, 0, 0, 0, 0, "zero_exchange"),
        (0, 0, 0, 1, 0, "unresolved"),
        (0, 0, -1, 0, 0, "unresolved"),
        (0, 0, 0, 0, 1e-15, "unresolved"),
        (0, 1, 0, 0, 0, "unresolved"),
        (1, -1, 0, 0, 0, "unresolved"),
        (1, 0.1, -2, 1, 0.2, "forced_export"),
    ],
)
def test_no_false_clearance(p0, p1, q0, q1, shunt, expected):
    assert classify(p0, p1, q0, q1, shunt) == expected
