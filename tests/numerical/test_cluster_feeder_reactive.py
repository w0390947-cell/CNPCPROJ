"""Check the feeder compensation candidate against independent AC point flow."""

import pytest

from experiments.optimization_goal.cluster_feeder_reactive import balance_feeder_reactive_power
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import point_box, propagate_device_command
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at, cluster_nodal_demands
from tests.support.cluster_safety import safety_domain


def test_feeder_reactive_candidate_reduces_exchange_without_changing_active_setpoints() -> None:
    region = safety_domain(reserve=False).regions[0]
    forecast = region.forecasts[0]
    load = forecast.load_q_mvar[1]
    with_reactive_load = forecast.model_copy(
        update={
            "load_q_mvar": (
                forecast.load_q_mvar[0],
                PowerInterval(low=load.low + 0.4, high=load.high + 0.4),
                forecast.load_q_mvar[2],
            ),
        }
    )
    region = region.model_copy(update={"forecasts": (with_reactive_load, *region.forecasts[1:])})
    state = region.initial
    model = cluster_model_at(region, 0)
    reference = TubeCommand(p_mw=state.p_mw, q_mvar=state.q_mvar)
    candidate = balance_feeder_reactive_power(region, state, reference, 0)

    def feeder_q(command: TubeCommand) -> float:
        endpoint = propagate_device_command(model, state, command)
        active, reactive = cluster_nodal_demands(region, point_box(endpoint), region.forecasts[0])
        result = radial_point_observation(
            region.network,
            tuple((band.low + band.high) / 2 for band in active),
            tuple((band.low + band.high) / 2 for band in reactive),
            branch_powers=True,
        )
        (root,) = [
            i
            for i, branch in enumerate(region.network.branches)
            if branch.parent == region.network.slack
            and region.network.buses[branch.child] == "load"
        ]
        return result.receiving_q_mvar[root]

    assert candidate.p_mw == reference.p_mw
    assert any(q != old for q, old in zip(candidate.q_mvar, reference.q_mvar, strict=True))
    assert abs(feeder_q(candidate)) < abs(feeder_q(reference))
    fixed_total = balance_feeder_reactive_power(
        region, state, reference, 0, preserve_total_svg_q=True
    )
    assert fixed_total == reference


def test_active_power_weights_prioritize_the_lightly_loaded_feeder() -> None:
    region = safety_domain(reserve=False).regions[0]
    forecast = region.forecasts[0]
    svg = region.devices.resources[-1]
    low_import_svg = svg.model_copy(update={"resource_id": "SC:svg:pv", "bus": "pv"})
    devices = region.devices.model_copy(
        update={"resources": (*region.devices.resources, low_import_svg)}
    )
    state = region.initial.model_copy(update={"p_mw": (0.0,) * 5, "q_mvar": (0.0,) * 5})
    zero = PowerInterval(low=0, high=0)
    reactive_load = PowerInterval(low=0.4, high=0.4)
    two_feeders = forecast.model_copy(
        update={
            "load_p_mw": (zero, PowerInterval(low=2, high=2), PowerInterval(low=0.2, high=0.2)),
            "load_q_mvar": (zero, reactive_load, reactive_load),
            "available_mw": (0.0,) * 5,
        }
    )
    region = region.model_copy(
        update={"devices": devices, "initial": state, "forecasts": (two_feeders,)}
    )
    reference = TubeCommand(p_mw=state.p_mw, q_mvar=state.q_mvar)
    equal = balance_feeder_reactive_power(region, state, reference, 0, preserve_total_svg_q=True)
    weighted = balance_feeder_reactive_power(
        region, state, reference, 0, preserve_total_svg_q=True, weight_by_active_power=True
    )

    assert equal == reference
    assert weighted.p_mw == reference.p_mw
    # The two leaf feeders have the same Q load, and the second imports 10 times less P.
    assert weighted.q_mvar[-2:] == pytest.approx((-0.5, 0.5))
