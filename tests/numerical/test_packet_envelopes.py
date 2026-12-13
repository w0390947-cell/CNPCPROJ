"""Exact bus-delta expectations for capacity projection in a held wind packet."""

from fractions import Fraction as F
from math import inf, nextafter

import pytest

from experiments.optimization_goal.benchmark_packet_envelopes import case
from oilfield_energy.modules.resources.contracts import RENEWABLE_RESPONSE_TOLERANCE


@pytest.mark.parametrize(
    "cap", [nextafter(0.25, 0), 0.25, nextafter(0.25, inf), nextafter(0.0, 1.0)]
)
def test_ratio_limit_and_preceding_active_floor_survive_a_rebound(cap):
    admission, _, _, _ = case(1, 1)
    floors = ((1.0,), (cap,), *((1.0,),) * 119)
    rows = admission._injection_envelopes((), ((),) * 121, floors, None)
    assert rows[0] == {}
    lower_q = F(-1, 8) if cap < 0.25 else F(0)
    assert rows[1] == {1: (F(cap) - F(1, 2), F(0), lower_q, F(0))}
    assert rows[119] == rows[1]
    # The incoming boundary's available power is zero.
    assert rows[120] == {1: (F(-1, 2), F(0), F(-1, 8), F(0))}


def test_selected_axes_accumulate_exact_tolerance_at_the_same_node():
    admission, _, _, _ = case(3, 5)
    floors = ((1.0, 1.0, 0.0),) * 121
    eps = F(RENEWABLE_RESPONSE_TOLERANCE)
    changed = ((F(nextafter(0.5, 0.0)), F(nextafter(0.5, inf))),) * 121
    rows = admission._injection_envelopes((1, 0), changed, floors, None)
    offset = sum(changed[0]) - 1
    assert (
        rows[0]
        == rows[119]
        == {1: (offset - 2 * eps, offset + 2 * eps, -2 * eps, 2 * eps)}
    )
    assert rows[120][1][:2] == (F(-1), offset + 2 * eps)
    assert rows[120][1][2:] == (-F(1, 8) - eps, F(1, 8) + eps)
