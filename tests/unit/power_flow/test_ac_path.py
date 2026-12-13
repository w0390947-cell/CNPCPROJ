"""Analytical two-bus checks of continuous AC path certification."""

from fractions import Fraction
from math import hypot, sqrt

import pytest
from pydantic import ValidationError

from oilfield_energy.modules.power_flow.api import (
    branch_reactive_power_bounds,
    certify_affine_ac_path,
    certify_sampled_ac_window,
    downstream_active_loss_lower_bounds,
    parent_terminal_import_lower_bounds,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    ACPathCertificate,
    PowerInterval,
)
from tests.support.ac_envelope import network


def _thermal_path(rating: float, depth: int):
    net = network()
    net = net.model_copy(
        update={
            "branches": (net.branches[0].model_copy(update={"rating_mva": rating}),),
            "enforce_power_factor": False,
            "pcc_min_mw": 0.0,
        }
    )
    zero, low, high = (PowerInterval(low=v, high=v) for v in (0, 0.2, 0.8))
    return certify_affine_ac_path(
        net,
        (zero, low),
        (zero, high),
        (zero, high),
        (zero, low),
        maximum_bisections=depth,
    )


def test_subdivision_certifies_the_complete_thermal_path():
    whole = _thermal_path(0.95, 0)
    assert not whole.certified
    assert "branch envelope" in whole.reason
    path = _thermal_path(0.95, 5)
    assert isinstance(path, ACPathCertificate)
    assert path == ACPathCertificate.model_validate_json(path.model_dump_json())

    for i in range(65):
        t = i / 64
        # The exact two-bus high-voltage branch follows from the quadratic in |V|².
        p, q, r, x = (0.2 + 0.6 * t) / 10, (0.8 - 0.6 * t) / 10, 0.01, 0.02
        a = 1 - 2 * (r * p + x * q)
        v2 = (a + sqrt(a * a - 4 * (r * r + x * x) * (p * p + q * q))) / 2
        ell = (p * p + q * q) / v2
        ps, qs = 10 * (p + r * ell), 10 * (q + x * ell)
        assert path.pcc_p_mw.contains(ps)
        assert path.pcc_q_mvar.contains(qs)
        for segment in path.segments:
            if segment.start_fraction <= t <= segment.end_fraction:
                assert segment.enclosure.voltage_bounds[1].contains(sqrt(v2))
                assert hypot(ps, qs) <= segment.enclosure.branch_mva_upper[0] <= 0.95

    invalid = path.model_dump()
    invalid["segments"][0]["end_fraction"] /= 2
    with pytest.raises(ValidationError, match="without gaps or overlaps"):
        ACPathCertificate.model_validate(invalid)


def test_subdivision_cannot_hide_a_thermal_violation_at_the_endpoint():
    assert hypot(0.2, 0.8) > 0.81
    result = _thermal_path(0.81, 5)
    assert not result.certified
    assert "branch envelope" in result.reason


def test_sampled_ac_window_covers_interior_peaks_and_shared_time_totals():
    base = network()
    edge = base.branches[0]
    radial = base.model_copy(
        update={
            "buses": ("0", "1", "2"),
            "branches": (edge, edge.model_copy(update={"child": 2})),
            "shunt_q_mvar": (0, 0, 0),
        }
    )

    def point(*values: float) -> tuple[PowerInterval, ...]:
        return tuple(PowerInterval(low=value, high=value) for value in values)

    q = (point(0, 0.04, 0.04),) * 3
    p = (point(0, 0.2, 0.6), point(0, 0.4, 0.4), point(0, 0.6, 0.2))
    grouped = certify_sampled_ac_window(radial, p, q)
    assert grouped.certified
    assert grouped.pcc_p_mw is not None and grouped.pcc_p_mw.low > 0.79
    constrained = radial.model_copy(
        update={"branches": (edge.model_copy(update={"rating_mva": 0.9}), radial.branches[1])}
    )
    peak = certify_sampled_ac_window(constrained, (p[0], point(0, 1.2, 0.2), p[2]), q)
    assert not peak.certified
    assert "branch envelope" in peak.reason


def test_receiving_power_uses_shared_time_and_only_downstream_losses():
    base = network()
    edge = base.branches[0]
    radial = base.model_copy(
        update={
            "buses": ("0", "1", "2"),
            "branches": (edge, edge.model_copy(update={"parent": 1, "child": 2})),
            "shunt_q_mvar": (0, 0, 0),
        }
    )

    def point(*values: float) -> tuple[PowerInterval, ...]:
        return tuple(PowerInterval(low=value, high=value) for value in values)

    first, last = point(0, 0.8, -0.6), point(0, 0.1, 0.5)
    bounds = receiving_active_lower_bounds(radial, first, last, point(0.3, 0.2))
    # Net demand behind the first line varies from 0.2 to 0.6 MW.
    # Only the second line contributes its 10 * 0.01 * 0.2**2 MW loss.
    assert bounds == pytest.approx((0.204, -0.6), abs=1e-12)
    parent_bounds = parent_terminal_import_lower_bounds(radial, first, last, point(0.3, 0.2))
    # Import at the parent reverses the sign and includes both lines' losses.
    assert parent_bounds == pytest.approx((-0.613, -0.504), abs=1e-12)


def test_reactive_branch_balance_keeps_downstream_shunts_and_terminal_losses():
    base = network()
    edge = base.branches[0]
    radial = base.model_copy(
        update={
            "buses": ("0", "1", "2"),
            "branches": (edge, edge.model_copy(update={"parent": 1, "child": 2})),
            "shunt_q_mvar": (0, 0, 0.1),
        }
    )

    def point(value: float) -> PowerInterval:
        return PowerInterval(low=value, high=value)

    cert = ACBoxCertificate(
        certified=True,
        voltage_center=((1, 0), (1, 0), (1, 0)),
        voltage_radius_pu=0.1,
        contraction_upper=0.2,
        high_voltage_uniqueness_upper=0.2,
        voltage_bounds=(point(1), point(1), PowerInterval(low=0.9, high=1.1)),
        branch_current_pu_bounds=(point(0.3), PowerInterval(low=0.2, high=0.4)),
        pcc_p_mw=PowerInterval(low=0.1, high=1),
        pcc_q_mvar=PowerInterval(low=0, high=1),
    )
    result = branch_reactive_power_bounds(
        radial,
        (point(0), point(0.8), point(-0.6)),
        (point(0), point(0.1), point(0.5)),
        cert,
    )
    assert (result.receiving_q_mvar[1].low, result.receiving_q_mvar[1].high) == pytest.approx(
        (-0.721, 0.419)
    )
    assert (result.sending_q_mvar[1].low, result.sending_q_mvar[1].high) == pytest.approx(
        (-0.713, 0.451)
    )
    assert (result.receiving_q_mvar[0].low, result.receiving_q_mvar[0].high) == pytest.approx(
        (0.087, 0.551)
    )
    assert (result.sending_q_mvar[0].low, result.sending_q_mvar[0].high) == pytest.approx(
        (0.105, 0.569)
    )


def test_downstream_loss_floor_uses_reactive_demand_and_excludes_own_loss():
    base = network()
    edge = base.branches[0]
    radial = base.model_copy(
        update={
            "buses": ("0", "1", "2"),
            "branches": (edge, edge.model_copy(update={"parent": 1, "child": 2})),
            "shunt_q_mvar": (0, 0, 0.1),
        }
    )
    p = tuple(map(Fraction, (0, 0, 3)))
    q = tuple(map(Fraction, (0, 0, 2)))
    losses = downstream_active_loss_lower_bounds(radial, p, q)
    voltage_upper = Fraction(radial.voltage_max_pu) ** 2
    minimum_q = 2 - Fraction(0.1) * voltage_upper
    analytical = Fraction(edge.r_pu) * (3**2 + minimum_q**2) / (10 * voltage_upper)
    assert Fraction(losses[0]) <= analytical
    assert losses == pytest.approx((float(analytical), 0.0), abs=1e-15)
    assert downstream_active_loss_lower_bounds(
        radial, tuple(-v for v in p), tuple(-v for v in q)
    ) == (0.0, 0.0)
