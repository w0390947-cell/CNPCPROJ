"""Check the order of the feeder, output and movement objectives."""

import pytest

from experiments.optimization_goal.cluster_redistribution import (
    redistribute_renewable_command,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    point_box,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
    TubeResource,
)
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterRegionDomain,
)
from tests.support.ac_envelope import network


@pytest.mark.parametrize(
    "availability,next_availability,second_alpha,second_initial,first_margin,expected",
    [
        (2.0, 2.0, 1.0, 0.2, 0.03, (0.97, 0.63)),
        (0.5, 0.5, 1.0, 0.2, 0.03, (0.97, 0.5)),
        (0.098897172, 0.09809778, 0.9816843611, 0.087029906, 0.03, (0.97, 0.09797778)),
        (2.0, 2.0, 1.0, 0.2, 0.15, (0.85, 0.75)),
    ],
    ids=["preserve-total", "curtail", "declining-capability-with-lag", "first-feeder-margin"],
)
def test_redistribution_serves_both_feeders_before_preserving_generation(
    availability, next_availability, second_alpha, second_initial, first_margin, expected
):
    zero = PowerInterval(low=0, high=0)
    base = network()
    radial = base.model_copy(
        update={
            "buses": ("0", "1", "2"),
            "branches": (
                *base.branches,
                base.branches[0].model_copy(update={"child": 2}),
            ),
            "shunt_q_mvar": (0, 0, 0),
        }
    )
    model = MultiDeviceModel(
        resources=tuple(
            TubeResource(
                resource_id=f"pv-{bus}",
                bus=bus,
                kind="pv",
                p=PowerInterval(low=0, high=2),
                q=zero,
                s_mva=2,
                alpha_p=alpha,
                ramp_p_mw=0.8,
            )
            for bus, alpha in (("1", 1.0), ("2", second_alpha))
        ),
        alpha_q=1,
        aggregate_q_ramp_mvar=0,
        step_minutes=1,
        storages=(),
        context_id="analytic-redistribution",
    )
    initial = MultiDeviceState(p_mw=(1.4, second_initial), q_mvar=(0, 0), storage_energy_mwh={})
    forecast = ClusterForecast(
        load_p_mw=(zero, PowerInterval(low=1, high=1), PowerInterval(low=2, high=2)),
        load_q_mvar=(zero, zero, zero),
        available_mw=(2, availability),
    )
    region = ClusterRegionDomain(
        region="analytic",
        network=radial,
        devices=model,
        forecasts=(
            forecast,
            forecast.model_copy(update={"available_mw": (2, next_availability)}),
        ),
        initial=initial,
        required_reserve_mw=0,
        recovery_deadline_minute=0,
    )
    reference = TubeCommand(p_mw=initial.p_mw, q_mvar=initial.q_mvar)
    command = redistribute_renewable_command(
        region, initial, reference, 0, 0.03, feeder_margins_mw={0: first_margin}
    )
    endpoint = certify_device_transition(
        cluster_model_at(region, 0), point_box(initial), command
    ).endpoint
    validate_device_box(cluster_model_at(region, 1), endpoint)
    assert tuple(power.high for power in endpoint.p_mw) == pytest.approx(expected, abs=1e-7)
