"""Synthetic analytic path inputs shared by independent sampling tests."""

from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.kernel.intervals import Interval as I
from oilfield_energy.modules.resources.contracts import (
    TubeCommand,
    TubeDeviceModel,
    TubeResource,
    TubeState,
)


def case():
    model = TubeDeviceModel(
        resources=(
            TubeResource(
                resource_id="pcs",
                bus="b",
                kind="storage",
                p=I(low=-4, high=4),
                q=I(low=-1, high=1),
                s_mva=5,
                alpha_p=0.5,
                ramp_p_mw=4,
            ),
        ),
        alpha_q=0.5,
        aggregate_q_ramp_mvar=1,
        step_minutes=1,
        energy_mwh=I(low=0, high=10),
        eta_charge=0.8,
        eta_discharge=0.5,
        context_id="analytic-crossing",
    )
    return (
        model,
        TubeState(p_mw=(-1,), q_mvar=(0,), energy_mwh=5),
        TubeCommand(p_mw=(3,), q_mvar=(1,)),
    )


def network():
    return RadialEnvelope(
        network_id="lossless",
        buses=("b",),
        branches=(),
        slack=0,
        base_mva=10,
        slack_voltage_pu=1,
        shunt_q_mvar=(0,),
        voltage_min_pu=0.9,
        voltage_max_pu=1.1,
        pcc_min_mw=0,
        pcc_max_mw=10,
        pf_min=0.8,
    )


def renewable_case():
    model, _, _ = case()
    wind = TubeResource(
        resource_id="wind",
        bus="b",
        kind="wind",
        p=I(low=0, high=2),
        q=I(low=-1, high=1),
        s_mva=2.2,
        q_over_p=0.3,
        alpha_p=0.5,
        ramp_p_mw=0.6,
    )
    model = model.model_copy(update={"resources": (wind, *model.resources)})
    initial = TubeState(p_mw=(1, 0), q_mvar=(0.3, 0), energy_mwh=5)
    command = TubeCommand(p_mw=(1, 0), q_mvar=(0.3, 0))
    return model, initial, command
