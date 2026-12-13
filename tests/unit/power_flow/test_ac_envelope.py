"""Independent closed-form and nodal checks of entire-box AC certificates."""

from decimal import Decimal, localcontext
from itertools import product

import numpy as np
from scipy.optimize import root

from oilfield_energy.modules.power_flow.api import (
    certified_ac_loss_bounds,
    certify_ac_box,
    certify_ac_box_with_branch_power,
    linearize_ac_dispatch,
    refine_ac_balance_certificate,
)
from oilfield_energy.modules.power_flow.contracts import (
    EnvelopeBranch,
)
from oilfield_energy.modules.power_flow.contracts import (
    PowerInterval as I,
)
from tests.support.ac_envelope import network


def test_fast_proposal_point_solver_matches_independent_quadratic_solution():
    from math import sqrt

    from oilfield_energy.modules.power_flow.api import radial_point_response

    p, q, r, x = 0.2, 0.02, 0.01, 0.02
    a = 1 - 2 * (r * p + x * q)
    v2 = (a + sqrt(a * a - 4 * (r * r + x * x) * (p * p + q * q))) / 2
    ell = (p * p + q * q) / v2
    actual = radial_point_response(network(), (0, 2), (0, 0.2))
    np.testing.assert_allclose(
        actual, (10 * (p + r * ell), 10 * (q + x * ell)), atol=1e-9, rtol=0
    )


def test_linear_ac_response_keeps_demand_sign_and_bus_order():
    response = linearize_ac_dispatch(network(), (0, 0), (0, 0), ("1", "0"), increment_mva=1e-6)
    np.testing.assert_array_equal(response.center, (0, 0, 1, 1, 0, 0, 0, 0))
    np.testing.assert_allclose(response.active_columns[0], (1, 0, 0, -0.001, 1, 0, 1, 0), atol=1e-8)
    np.testing.assert_allclose(response.reactive_columns[0], (0, 1, 0, -0.002, 0, 1, 0, 1), atol=1e-8)
    np.testing.assert_allclose(response.active_columns[1], (1, 0, 0, 0, 0, 0, 0, 0), atol=1e-8)


def test_uncertain_slack_encloses_independent_high_precision_solutions():
    net = network().model_copy(
        update={"slack_voltage_bounds_pu": I(low=0.998, high=1.002)}
    )
    pbox, qbox = (
        (I(low=0, high=0), I(low=1.99, high=2.01)),
        (I(low=0, high=0), I(low=0.19, high=0.21)),
    )
    cert = certify_ac_box(net, pbox, qbox)
    assert cert.certified, cert.reason
    assert cert.model == "radial-ac-disc-v2"
    assert cert.slack_voltage_input_pu == net.slack_voltage_bounds_pu
    losses = certified_ac_loss_bounds(net, cert)
    refined = refine_ac_balance_certificate(
        net, cert, I(low=1.99, high=2.01), I(low=0.19, high=0.21)
    )
    with localcontext() as ctx:
        ctx.prec = 60
        r, x = Decimal.from_float(0.01), Decimal.from_float(0.02)
        for uv, pv, qv in product(
            np.linspace(0.998, 1.002, 5),
            np.linspace(1.99, 2.01, 5),
            np.linspace(0.19, 0.21, 5),
        ):
            u, p, q = (
                Decimal.from_float(float(uv)),
                Decimal.from_float(float(pv)) / 10,
                Decimal.from_float(float(qv)) / 10,
            )
            a = u * u - 2 * (r * p + x * q)
            v2 = (a + (a * a - 4 * (r * r + x * x) * (p * p + q * q)).sqrt()) / 2
            ell = (p * p + q * q) / v2
            ps, qs = 10 * (p + r * ell), 10 * (q + x * ell)
            for bounds, value in (
                (cert.voltage_bounds[0], u),
                (cert.voltage_bounds[1], v2.sqrt()),
                (cert.branch_current_pu_bounds[0], ell.sqrt()),
                (cert.pcc_p_mw, ps),
                (cert.pcc_q_mvar, qs),
                (refined.pcc_p_mw, ps),
                (refined.pcc_q_mvar, qs),
                (losses[0], 10 * r * ell),
                (losses[1], 10 * x * ell),
            ):
                assert (
                    Decimal.from_float(bounds.low)
                    <= value
                    <= Decimal.from_float(bounds.high)
                )
            assert (ps * ps + qs * qs).sqrt() <= Decimal.from_float(
                cert.branch_mva_upper[0]
            )


def test_uncertain_slack_with_tap_and_shunts_matches_independent_nodal_equations():
    net = network().model_copy(
        update={
            "slack_voltage_bounds_pu": I(low=0.998, high=1.002),
            "shunt_q_mvar": (0.05, 0.4),
            "branches": (
                EnvelopeBranch(
                    parent=0, child=1, r_pu=0.01, x_pu=0.02, tap=1.01, rating_mva=10
                ),
            ),
        }
    )
    cert, (sending_p,) = certify_ac_box_with_branch_power(
        net,
        (I(low=0.1, high=0.1), I(low=1.99, high=2.01)),
        (I(low=0.01, high=0.01), I(low=0.59, high=0.61)),
    )
    assert cert.certified, cert.reason
    refined = refine_ac_balance_certificate(
        net, cert, I(low=2.09, high=2.11), I(low=0.60, high=0.62)
    )
    z, tap = 0.01 + 0.02j, 1.01
    for u, p, q in product((0.998, 1.0, 1.002), (1.99, 2.0, 2.01), (0.59, 0.60, 0.61)):
        demand = complex(p, q) / 10

        def equation(values):
            voltage = complex(*values)
            residual = (
                (voltage - u / tap) / z
                + (demand / voltage).conjugate()
                + 1j * 0.04 * voltage
            )
            return [residual.real, residual.imag]

        solved = root(equation, [u / tap, 0.0])
        assert solved.success
        voltage = complex(*solved.x)
        current = (u / tap - voltage) / z
        assert sending_p.contains((u / tap * current.conjugate() * 10).real)
        pcc = (
            u
            * (current / tap + complex(0.01, -0.001) / u + 1j * 0.005 * u).conjugate()
            * 10
        )
        assert cert.voltage_bounds[1].contains(abs(voltage))
        assert cert.pcc_p_mw.contains(pcc.real) and cert.pcc_q_mvar.contains(pcc.imag)
        assert refined.pcc_p_mw.contains(pcc.real) and refined.pcc_q_mvar.contains(
            pcc.imag
        )
        assert (
            max(u / tap, abs(voltage)) * abs(current) * 10 <= cert.branch_mva_upper[0]
        )


def test_branch_power_shows_reverse_flow_under_positive_pcc_import():
    net = network().model_copy(update={
        "buses": ("0", "1", "2"),
        "shunt_q_mvar": (0, 0, 0),
        "branches": (
            network().branches[0],
            EnvelopeBranch(parent=1, child=2, r_pu=0.01, x_pu=0.02, tap=1.01, rating_mva=10),
        ),
    })
    zero = I(low=0, high=0)
    p = (zero, I(low=2, high=2), I(low=-0.5, high=-0.5))
    q = (zero, zero, zero)
    cert, (trunk, leaf) = certify_ac_box_with_branch_power(net, p, q)
    assert cert == certify_ac_box(net, p, q)
    assert cert.certified and cert.pcc_p_mw.low > 0
    assert trunk.low > 0 and leaf.high < 0

    _, (_, uncertain_leaf) = certify_ac_box_with_branch_power(
        net, (*p[:2], I(low=-0.01, high=0.01)), q
    )
    assert uncertain_leaf.low < 0 < uncertain_leaf.high


def test_root_voltage_uncertainty_is_not_reduced_to_its_safe_center():
    net = network().model_copy(
        update={"slack_voltage_bounds_pu": I(low=0.94, high=1.06)}
    )
    cert = certify_ac_box(
        net,
        (I(low=0, high=0), I(low=2, high=2)),
        (I(low=0, high=0), I(low=0.2, high=0.2)),
    )
    assert not cert.certified


def test_box_contains_exact_two_bus_high_voltage_solutions_at_corners_and_interior():
    net = network()
    cert = certify_ac_box(
        net,
        (I(low=0, high=0), I(low=1.99, high=2.01)),
        (I(low=0, high=0), I(low=0.19, high=0.21)),
    )
    assert cert.certified
    assert cert.contraction_upper < 1 and cert.high_voltage_uniqueness_upper < 1
    loss_p, loss_q = certified_ac_loss_bounds(net, cert)
    refined = refine_ac_balance_certificate(
        net, cert, I(low=1.99, high=2.01), I(low=0.19, high=0.21)
    )
    assert refined.certified and refined.balance_scope == "aggregate_constrained_box"
    with localcontext() as ctx:
        ctx.prec = 60
        r, x = Decimal.from_float(0.01), Decimal.from_float(0.02)
        for pv, qv in product(np.linspace(1.99, 2.01, 5), np.linspace(0.19, 0.21, 5)):
            p, q = (
                Decimal.from_float(float(pv)) / 10,
                Decimal.from_float(float(qv)) / 10,
            )
            z2, a = r * r + x * x, 1 - 2 * (r * p + x * q)
            ell = (a - (a * a - 4 * z2 * (p * p + q * q)).sqrt()) / (2 * z2)
            ps, qs = 10 * (p + r * ell), 10 * (q + x * ell)
            voltage = (a - z2 * ell).sqrt()
            assert (
                Decimal.from_float(loss_p.low)
                <= 10 * r * ell
                <= Decimal.from_float(loss_p.high)
            )
            assert (
                Decimal.from_float(loss_q.low)
                <= 10 * x * ell
                <= Decimal.from_float(loss_q.high)
            )
            current = ell.sqrt()
            cb = cert.branch_current_pu_bounds[0]
            assert Decimal.from_float(cb.low) <= current <= Decimal.from_float(cb.high)
            assert (
                Decimal.from_float(refined.pcc_p_mw.low)
                <= ps
                <= Decimal.from_float(refined.pcc_p_mw.high)
            )
            assert (
                Decimal.from_float(refined.pcc_q_mvar.low)
                <= qs
                <= Decimal.from_float(refined.pcc_q_mvar.high)
            )
            assert (
                Decimal.from_float(cert.pcc_p_mw.low)
                <= ps
                <= Decimal.from_float(cert.pcc_p_mw.high)
            )
            assert (
                Decimal.from_float(cert.pcc_q_mvar.low)
                <= qs
                <= Decimal.from_float(cert.pcc_q_mvar.high)
            )
            assert (
                Decimal.from_float(cert.voltage_bounds[1].low)
                <= voltage
                <= Decimal.from_float(cert.voltage_bounds[1].high)
            )
            assert float((ps * ps + qs * qs).sqrt()) <= cert.branch_mva_upper[0]


def test_tap_shunt_certificate_contains_independent_nodal_newton_solution():
    net = network().model_copy(
        update={
            "shunt_q_mvar": (0.05, 0.4),
            "branches": (
                EnvelopeBranch(
                    parent=0, child=1, r_pu=0.01, x_pu=0.02, tap=1.01, rating_mva=10
                ),
            ),
        }
    )
    cert = certify_ac_box(
        net,
        (I(low=0.1, high=0.1), I(low=1.99, high=2.01)),
        (I(low=0.01, high=0.01), I(low=0.59, high=0.61)),
    )
    assert cert.certified, cert.reason
    loss_p, loss_q = certified_ac_loss_bounds(net, cert)
    z, tap = 0.01 + 0.02j, 1.01
    for p, q in product((1.99, 2.01), (0.59, 0.61)):
        s = complex(p, q) / 10

        def equation(v):
            voltage = complex(*v)
            residual = (
                (voltage - 1 / tap) / z
                + (s / voltage).conjugate()
                + 1j * 0.04 * voltage
            )
            return [residual.real, residual.imag]

        solved = root(equation, [0.98, 0])
        assert solved.success
        voltage = complex(*solved.x)
        current = (1 / tap - voltage) / z
        pcc = 10 * (current / tap + complex(0.01, -0.001) + 1j * 0.005).conjugate()
        assert loss_p.contains(pcc.real - 0.1 - p)
        assert loss_q.contains(pcc.imag - 0.01 - q)
        assert cert.pcc_p_mw.contains(pcc.real) and cert.pcc_q_mvar.contains(pcc.imag)
        assert cert.voltage_bounds[1].contains(abs(voltage))
        assert (
            max(abs(voltage), 1 / tap) * abs(current) * 10 <= cert.branch_mva_upper[0]
        )


def test_numerically_solvable_points_do_not_bypass_thermal_or_voltage_envelopes():
    p, q = (
        (I(low=0, high=0), I(low=2, high=2)),
        (I(low=0, high=0), I(low=0.2, high=0.2)),
    )
    net = network()
    tight = net.model_copy(
        update={"branches": (net.branches[0].model_copy(update={"rating_mva": 1}),)}
    )
    assert "branch" in certify_ac_box(tight, p, q).reason
    failed = certify_ac_box(tight, p, q)
    assert (
        refine_ac_balance_certificate(
            tight, failed, I(low=2, high=2), I(low=0.2, high=0.2)
        )
        == failed
    )
    import pytest

    with pytest.raises(ValueError, match="complete certified AC"):
        certified_ac_loss_bounds(tight, failed)
    tight = net.model_copy(update={"voltage_min_pu": 0.999})
    assert "voltage" in certify_ac_box(tight, p, q).reason
    tight = net.model_copy(update={"pcc_max_mw": 2.0})
    assert "PCC" in certify_ac_box(tight, p, q).reason
