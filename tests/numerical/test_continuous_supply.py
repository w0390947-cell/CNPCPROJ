"""Separate proven PF violations, uncertain crossings and terminal directions."""

from fractions import Fraction as F

import pytest

from experiments.optimization_goal.continuous_supply import SupplyBounds
from tests.support.ac_envelope import network


def point(p, q):
    return ((F(0), F(p)), (F(0), F(q)))


def test_whole_minute_preserves_receiving_and_negative_donor_sign():
    stats = SupplyBounds(network(), 0)
    stats.add([point(1, 0)] * 61)
    row = stats.report()
    assert row["seconds"] == 60 and row["receiving_floor_mw"][0] == 1
    assert row["donor_import_mw"][0] < row["donor_import_mw"][1] == -1
    assert row["exchange"]["integrated_power_factor_lower"] > 0.99
    assert row["low_pf_intervals"] == row["uncertain_pf_intervals"] == []


@pytest.mark.parametrize("q", [-1, 1])
def test_transition_second_is_distinct_from_whole_seconds_below_pf(q):
    stats = SupplyBounds(network())
    stats.add([point(1, 0)] * 30 + [point(1, q)] * 31)
    row = stats.report()
    assert row["uncertain_pf_intervals"] == [[29, 30]]
    assert row["low_pf_intervals"] == [[30, 60]]
    assert row["seconds"] == 60


def test_rejects_missing_last_endpoint_and_pcc_violation():
    stats = SupplyBounds(network())
    with pytest.raises(ValueError, match="both endpoints"):
        stats.add([point(1, 0)] * 60)
    with pytest.raises(ValueError, match="unproven AC interval 59"):
        stats.add([point(1, 0)] * 60 + [point(-1, 0)])


@pytest.mark.parametrize("rating,passes", [(0.95, True), (0.81, False)])
def test_refine_only_failed_seconds_without_masking_endpoint_overloads(rating, passes):
    base = network()
    line = base.branches[0].model_copy(update={"rating_mva": rating})
    grid = base.model_copy(update={"branches": (line,), "enforce_power_factor": False})
    samples = [point(0.2, 0.8)] * 30 + [point(0.8, 0.2)] * 31
    with pytest.raises(ValueError):
        SupplyBounds(grid).add(samples)
    proof = SupplyBounds(grid, maximum_bisections=5)
    if not passes:
        with pytest.raises(ValueError, match="unproven AC interval"):
            proof.add(samples)
        return
    proof.add(samples)
    assert proof.refined_seconds == [29]
    assert proof.seconds == 60
    assert proof.floor[0] > 0 and proof.loading <= 1
