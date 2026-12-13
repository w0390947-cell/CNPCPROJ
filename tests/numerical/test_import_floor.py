"""Lossless radial necessary conditions must not overstate deficits."""

from types import SimpleNamespace as Record

import pytest

from experiments.optimization_goal.held_import_floor import bounds


def network(target):
    return Record(
        network={"buses": [{"bus_id": "a"}, {"bus_id": "b"}]},
        step_minutes=15, periods=2, p_load_mw=((5., 1.), (4., 1.)),
        wind=[Record(bus="a", available_mw=(2., 2.), initial_p=Record(value=.5))],
        pv=[Record(bus="b", available_mw=(1., 1.), initial_p=None)],
        storage=[Record(bus="a", minimum_mwh=.25, initial_mwh=1., terminal_mwh=target, power_mw=2.)],
        terminal_energy_tolerance_mwh=0.,
    )


def test_opening_direction_independent_of_return_constraint():
    held = bounds(network(1.), {"a"}, 2.)
    free = bounds(network(None), {"a"}, 2.)
    assert held["opening_deficit_mw"] == free["opening_deficit_mw"] == .5
    assert held["energy_deficit_mwh"] == .25
    assert held["one_second_transition_deficit_mwh"] == pytest.approx(.25 - 1/3600)
    assert free["storage_discharge_upper_mwh"] == .75
    assert free["energy_deficit_mwh"] == 0.


def test_unused_storage_and_generation_cannot_cross_a_cut():
    branch = bounds(network(1.), {"b"}, 1.)
    assert branch["opening_import_lower_mw"] == branch["storage_discharge_upper_mwh"] == 0.
    assert branch["minimum_net_load_mw"] == [0., 0.]
    assert branch["transition_allowance_mwh"] == 0.
