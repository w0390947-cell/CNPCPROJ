"""Independent two-bus quadratic with a fixed tap and voltage-dependent shunts."""

from math import hypot, sqrt

import pytest

from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import EnvelopeBranch, RadialEnvelope


def test_observed_voltage_both_branch_ends_and_pcc_match_analytic_solution():
    # Sending-side series voltage is V0/tap. Receiving demand is p+j(q-b*v^2).
    # Squared-voltage equation has coefficients below, independent of the sweep.
    r, x, tap, p, q, b = 0.01, 0.02, 1.03, 0.2, 0.03, 0.04
    z2 = r * r + x * x
    a = 1 - 2 * x * b + z2 * b * b
    c1 = 2 * (r * p + x * q) - 2 * z2 * q * b - 1 / tap**2
    c0 = z2 * (p * p + q * q)
    v2 = (-c1 + sqrt(c1 * c1 - 4 * a * c0)) / (2 * a)
    qr = q - b * v2
    ell = (p * p + qr * qr) / v2
    ps, qs = 10 * (p + r * ell), 10 * (qr + x * ell)
    network = RadialEnvelope(
        network_id="analytic-tap-shunt",
        buses=("0", "1"),
        slack=0,
        branches=(
            EnvelopeBranch(parent=0, child=1, r_pu=r, x_pu=x, tap=tap, rating_mva=10),
        ),
        base_mva=10,
        slack_voltage_pu=1,
        shunt_q_mvar=(0.1, 0.4),
        voltage_min_pu=0.9,
        voltage_max_pu=1.1,
        pcc_min_mw=0.1,
        pcc_max_mw=5,
        pf_min=0.8,
    )
    actual = radial_point_observation(network, (0, 2), (0, 0.3))
    assert actual.voltage_pu == pytest.approx((1, sqrt(v2)), abs=1e-9)
    assert actual.sending_mva == pytest.approx((hypot(ps, qs),), abs=1e-9)
    assert actual.receiving_mva == pytest.approx((10 * hypot(p, qr),), abs=1e-9)
    assert actual.pcc_p_mw == pytest.approx(ps, abs=1e-9)
    assert actual.pcc_q_mvar == pytest.approx(qs - 0.1, abs=1e-9)
