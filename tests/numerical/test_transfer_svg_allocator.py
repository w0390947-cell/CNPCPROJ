"""Regional ramp budgets follow equipment ownership even after an electrical transfer."""

from types import SimpleNamespace

import numpy as np
import pytest

from experiments.optimization_goal.radial_transfer import SupplyComponent
from experiments.optimization_goal.transfer_svg_allocator import Movement, allocate, loss_ordered
from oilfield_energy.modules.power_flow.api import radial_point_observation
from tests.support.ac_envelope import network


def test_electrical_components_share_ramps_without_spending_one_twice():
    moves = (Movement(0, 0, 0, 1.), Movement(0, 1, 1, 1.), Movement(1, 1, 0, .4))
    # Two 1 MVAr requests. The first region shares 0.8 MVAr, the other can
    # serve just the second component. Each source must obtain 0.6 MVAr.
    assert allocate(moves, (.8, .4), (1., 1.)) == pytest.approx((.6, .2, .4), abs=1e-7)


def test_unserved_component_does_not_hide_reachable_response():
    moves = (Movement(0, 1, 0, 1.),)
    assert allocate(moves, (.8,), (1., .4)) == pytest.approx((.4,))
    assert allocate(moves, (0.,), (1., .4)) == pytest.approx((0.,))
    with pytest.raises(ValueError, match="duplicate"):
        allocate(moves * 2, (.8,), (1., .4))


def test_same_total_response_prefers_local_reactive_compensation_to_slack_injection():
    grid = network()
    component = SupplyComponent(grid, ((0, 0), (0, 1)), None)
    p, q = (0., 1.), (0., .3)
    point = radial_point_observation(grid, p, q)
    member = SimpleNamespace(network=grid, devices=SimpleNamespace(
        resources=(SimpleNamespace(bus="0"), SimpleNamespace(bus="1")),
    ))
    moves = (Movement(0, 0, 0, 1.), Movement(0, 0, 1, 1.))
    changes = loss_ordered(
        (member,), [(component, p, q, point)], moves, np.array([.5]), (.3, 0.), [1],
    )
    assert sum(changes) == pytest.approx(.3)
    assert changes[1] > .29
