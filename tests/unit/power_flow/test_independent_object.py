"""Newton/Y-bus validation against analytic two-bus flow and packaged networks."""

from math import sqrt
import pytest
from oilfield_energy.modules.power_flow.api import independent_ac_observation, radial_point_observation
from oilfield_energy.modules.power_flow.contracts import EnvelopeBranch
from tests.support.baseline_study import small_study
from tests.support.baseline_planner import planner_fixture


def test_resistive_two_bus_has_high_voltage_analytic_solution():
    net = small_study().domain.regions[0].network.model_copy(update={
        "buses": ("0", "1"), "base_mva": 1, "shunt_q_mvar": (0, 0),
        "branches": (EnvelopeBranch(parent=0, child=1, r_pu=0.1, x_pu=0, tap=1, rating_mva=2),),
    })
    result = independent_ac_observation(net, (0, 0.5), (0, 0))
    voltage = (1 + sqrt(1 - 4 * 0.1 * 0.5)) / 2
    assert result.voltage_pu[1] == pytest.approx(voltage, abs=1e-9)
    assert result.pcc_p_mw == pytest.approx((1 - voltage) / 0.1, abs=1e-9)


def test_independent_newton_matches_sweep_with_taps_and_fixed_shunts():
    _, domain, _ = planner_fixture()
    for r in domain.regions:
        p = tuple((x.low + x.high) / 2 for x in r.forecasts[0].load_p_mw)
        q = tuple((x.low + x.high) / 2 for x in r.forecasts[0].load_q_mvar)
        expected = radial_point_observation(r.network, p, q)
        actual = independent_ac_observation(r.network, p, q)
        assert actual.voltage_pu == pytest.approx(expected.voltage_pu, abs=1e-9)
        assert actual.pcc_p_mw == pytest.approx(expected.pcc_p_mw, abs=1e-8)
        assert actual.pcc_q_mvar == pytest.approx(expected.pcc_q_mvar, abs=1e-8)
        assert actual.sending_mva == pytest.approx(expected.sending_mva, abs=1e-8)
