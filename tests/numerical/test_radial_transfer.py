"""Alternative supply paths must conserve every connected node and its injections."""

import pytest

from experiments.optimization_goal.radial_transfer import transfer
from tests.support.ac_envelope import network


def test_replacing_unloaded_terminal_does_not_merge_slacks_or_double_count_line():
    donor = network()
    variant = transfer(donor, network(), "1", "1", 2)
    component, = variant.components
    assert component.axes == ((0, 0), (1, 1))
    assert component.link == 0
    assert len(component.grid.branches) == 1
    assert component.grid.branches[0].r_pu == 0.02
    assert donor.branches[0].r_pu == 0.01
    assert variant.map_values(((0.0, 0.0), (0.0, 1.5))) == ((0.0, 1.5),)
    for rows in (((0, 1), (0, 2)), ((0, 0), (1, 2))):
        with pytest.raises(ValueError, match="injection"):
            variant.map_values(rows)


def test_remaining_root_feeder_stays_with_original_source():
    original = network()
    receiver = original.model_copy(update={
        "buses": ("0", "1", "2"), "shunt_q_mvar": (0., .02, .01),
        "branches": (*original.branches, original.branches[0].model_copy(update={"child": 2})),
    })
    variant = transfer(original, receiver, "1", "1", 1)
    joined, retained = variant.components
    assert retained.link is None and retained.axes == ((1, 0), (1, 2))
    assert joined.grid.shunt_q_mvar == (0., .02)
    assert retained.grid.shunt_q_mvar == (0., .01)
    assert variant.map_values(((0., 0.), (0., 1., 2.))) == ((0., 1.), (0., 2.))


def test_transfer_rejects_source_removal_charged_stub_and_mixed_bases():
    donor = network()
    with pytest.raises(ValueError, match="leaf"):
        transfer(donor, network(), "0", "1", 1)
    with pytest.raises(ValueError, match="shunt"):
        transfer(donor.model_copy(update={"shunt_q_mvar": (0, .1)}), network(), "1", "1", 1)
    with pytest.raises(ValueError, match="common power"):
        transfer(donor, network().model_copy(update={"base_mva": 5}), "1", "1", 1)
