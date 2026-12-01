"""Shared two-bus analytical network for AC enclosure checks."""

from oilfield_energy.modules.power_flow.contracts import EnvelopeBranch, RadialEnvelope


def network():
    return RadialEnvelope(
        network_id="analytic",
        buses=("0", "1"),
        branches=(
            EnvelopeBranch(
                parent=0, child=1, r_pu=0.01, x_pu=0.02, tap=1, rating_mva=10
            ),
        ),
        slack=0,
        base_mva=10,
        slack_voltage_pu=1,
        shunt_q_mvar=(0, 0),
        voltage_min_pu=0.95,
        voltage_max_pu=1.05,
        pcc_min_mw=0.1,
        pcc_max_mw=5,
        pf_min=0.9,
    )
