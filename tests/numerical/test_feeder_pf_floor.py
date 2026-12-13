"""Necessary root import in a three-bus chain with load at the intermediate bus."""

from fractions import Fraction as F
from math import hypot
from types import SimpleNamespace

import pytest

from experiments.optimization_goal.feeder_pf_floor import (
    candidates,
    coefficients,
    identity_error,
    necessary_mw,
)
from oilfield_energy.modules.power_flow.api import radial_point_observation
from tests.support.ac_envelope import network


def grid(tap):
    net = network()
    root = net.branches[0]
    downstream = root.model_copy(update={"parent": 1, "child": 2, "tap": tap})
    return net.model_copy(
        update={
            "branches": (root, downstream),
            "buses": ("A", "B", "C"),
            "shunt_q_mvar": (0.0, 0.0, 0.0),
        }
    )


def test_screen_requires_an_uncontrollable_middle_node_without_a_shunt():
    g = grid(1.0)

    def matches(resource_ids, shunt=0.0):
        domain = SimpleNamespace(
            network=g.model_copy(update={"shunt_q_mvar": (0.0, shunt, 0.0)}),
            devices=SimpleNamespace(
                resources=[SimpleNamespace(bus=b) for b in resource_ids]
            ),
        )
        return list(candidates(domain))

    assert matches(["C"]) == [(0, 1)]
    assert not matches(["B", "C"])
    assert not matches(["C"], 0.1)


def test_more_reactive_demand_and_tighter_pf_raise_the_floor():
    g = grid(1 / 1.05)

    def floor(pf, q):
        return necessary_mw(coefficients(g, 0, 1, pf), 0.05, q)

    assert 0 < floor(F(9, 10), 0.01) < floor(F(9, 10), 0.04) < floor(F(1), 0.04)
    assert necessary_mw(coefficients(grid(1), 0, 1, F(9, 10)), 0.05, 0.04) == 0
    with pytest.raises(ValueError):
        floor(F(0), 0.04)


@pytest.mark.parametrize("tap", [1, 1 / 1.05, 0.952])
def test_point_flows_obey_both_voltage_equations_and_necessary_floor(tap):
    g = grid(tap)
    floor = necessary_mw(coefficients(g, 0, 1, F(9, 10)), 0.05, 0.01)
    eligible = 0
    for p in (-0.04, 0.0, 0.05, 0.2, 0.7, 2.0):
        for q in (-0.02, 0.0, 0.03, 0.1, 0.4):
            flow = radial_point_observation(
                g, (0.0, 0.05, p), (0.0, 0.01, q), branch_powers=True
            )
            assert identity_error(g, 0, 1, flow, 0.05, 0.01) < 1e-9
            received = flow.receiving_p_mw[0]
            if (
                max(flow.voltage_pu) <= g.voltage_max_pu
                and min(flow.voltage_pu) >= g.voltage_min_pu
                and received >= 0.9 * hypot(received, flow.receiving_q_mvar[0])
            ):
                assert received >= floor - 1e-10
                eligible += 1
    assert eligible > 0
