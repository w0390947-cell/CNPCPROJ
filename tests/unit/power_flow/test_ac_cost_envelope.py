"""Cost bounds survive engineering violations without granting a safety claim."""

from decimal import Decimal, localcontext
from itertools import product

from oilfield_energy.modules.power_flow.api import certify_ac_box, enclose_ac_power
from oilfield_energy.modules.power_flow.contracts import PowerInterval as I
from tests.support.ac_envelope import network


def test_voltage_thermal_and_pf_violation_does_not_remove_ac_cost_enclosure():
    base = network()
    net = base.model_copy(
        update={
            "voltage_min_pu": 0.999,
            "branches": (base.branches[0].model_copy(update={"rating_mva": 0.1}),),
            "pcc_max_mw": 0.2,
            "pf_min": 0.9999,
        }
    )
    pbox = (I(low=0, high=0), I(low=1.99, high=2.01))
    qbox = (I(low=0, high=0), I(low=0.19, high=0.21))
    assert not certify_ac_box(net, pbox, qbox).certified
    cost = enclose_ac_power(net, pbox, qbox)
    assert cost.enclosed and not cost.engineering_safety_certified
    assert cost.voltage_floor_pu < net.voltage_min_pu
    with localcontext() as context:
        context.prec = 60
        r, x = Decimal.from_float(0.01), Decimal.from_float(0.02)
        for active, reactive in product((1.99, 2, 2.01), (0.19, 0.2, 0.21)):
            p, q = Decimal.from_float(active) / 10, Decimal.from_float(reactive) / 10
            a = 1 - 2 * (r * p + x * q)
            v2 = (a + (a * a - 4 * (r * r + x * x) * (p * p + q * q)).sqrt()) / 2
            current2 = (p * p + q * q) / v2
            for bounds, value in (
                (cost.pcc_p_mw, 10 * (p + r * current2)),
                (cost.pcc_q_mvar, 10 * (q + x * current2)),
            ):
                assert (
                    Decimal.from_float(bounds.low)
                    <= value
                    <= Decimal.from_float(bounds.high)
                )


def test_missing_mathematical_existence_is_still_unknown():
    cost = enclose_ac_power(
        network(),
        (I(low=0, high=0), I(low=500, high=501)),
        (I(low=0, high=0), I(low=300, high=301)),
    )
    assert not cost.enclosed and cost.pcc_p_mw is None
