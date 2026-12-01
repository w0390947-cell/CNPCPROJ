"""Analytic ramp bounds retain response/source correlation and settling interiors."""

from fractions import Fraction

import pytest

from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.resources.api import certify_device_transition, point_box
from oilfield_energy.modules.resources.contracts import TubeBox, TubeCommand, TubeState
from tests.support.baseline_study import small_study


def setup_model(*, p_ramp=0.3, q_ramp=0.3, alpha_q=0.5):
    model = small_study().domain.regions[0].devices
    resource = model.resources[0].model_copy(
        update={"alpha_p": 0.5, "ramp_p_mw": p_ramp, "q": Interval(low=-1, high=1), "s_mva": 2}
    )
    return model.model_copy(
        update={
            "resources": (resource,),
            "alpha_q": alpha_q,
            "aggregate_q_ramp_mvar": q_ramp,
            "settling_resolution": 0.001,
        }
    )


def test_uncertain_sources_do_not_invent_cross_state_ramp_movements():
    model = setup_model()
    # y=p/2: actual maximum displacement 0.25, not |0.25-(-0.5)|=0.75.
    box = TubeBox(
        p_mw=(Interval(low=-0.5, high=0.5),),
        q_mvar=(Interval(low=-0.5, high=0.5),),
        energy_mwh=Interval(low=1, high=1),
    )
    command = TubeCommand(p_mw=(0,), q_mvar=(0,))
    proof = certify_device_transition(model, box, command)
    assert proof.endpoint.p_mw[0] == Interval(low=-0.25, high=0.25)
    assert proof.endpoint.q_mvar[0] == Interval(low=-0.25, high=0.25)
    for p in (-0.5, -0.25, 0, 0.25, 0.5):
        state = TubeState(p_mw=(p,), q_mvar=(p,), energy_mwh=1)
        actual = certify_device_transition(model, point_box(state), command)
        assert abs(actual.endpoint.p_mw[0].high - p) <= 0.25
    with pytest.raises(ValueError, match="P movement"):
        certify_device_transition(model, box, TubeCommand(p_mw=(0.4,), q_mvar=(0,)))
    with pytest.raises(ValueError, match="Q aggregate"):
        certify_device_transition(model, box, TubeCommand(p_mw=(0,), q_mvar=(0.4,)))


def test_settling_can_have_larger_interior_movement_than_either_endpoint():
    model = setup_model(q_ramp=0.0005, alpha_q=0.1)
    box = TubeBox(
        p_mw=(Interval(low=0, high=0),),
        q_mvar=(Interval(low=-0.003, high=0.003),),
        energy_mwh=Interval(low=1, high=1),
    )
    command = TubeCommand(p_mw=(0,), q_mvar=(0,))
    # At the endpoints the unsnapped displacement is only 0.0003. At q=0.001
    # the response snaps to zero, moving 0.001; checking endpoints alone fails.
    assert Fraction(1, 10) * Fraction(3, 1000) < Fraction(5, 10000)
    with pytest.raises(ValueError, match="Q aggregate"):
        certify_device_transition(model, box, command)
    interior = TubeState(p_mw=(0,), q_mvar=(0.001,), energy_mwh=1)
    with pytest.raises(ValueError, match="Q aggregate"):
        certify_device_transition(model, point_box(interior), command)
    accepted = model.model_copy(update={"aggregate_q_ramp_mvar": 0.0012})
    certify_device_transition(accepted, box, command)


def test_unit_response_and_exact_singleton_budget_keep_the_original_boundary():
    model = setup_model(p_ramp=0.5, q_ramp=1)
    resource = model.resources[0].model_copy(update={"alpha_p": 1.0})
    instant = model.model_copy(update={"resources": (resource,)})
    box = TubeBox(
        p_mw=(Interval(low=-0.5, high=0.5),),
        q_mvar=(Interval(low=0, high=0),),
        energy_mwh=Interval(low=1, high=1),
    )
    command = TubeCommand(p_mw=(0,), q_mvar=(0,))
    assert certify_device_transition(instant, box, command).endpoint.p_mw[0] == Interval(
        low=0, high=0
    )
    state = TubeState(p_mw=(1,), q_mvar=(0,), energy_mwh=1)
    assert certify_device_transition(model, point_box(state), command).endpoint.p_mw[0] == Interval(
        low=0.5, high=0.5
    )


def test_complete_call_return_from_a_power_box_keeps_the_same_ramp_limit():
    from oilfield_energy.workflows.cluster_execution.api import (
        bind_cluster_domain,
        certify_full_reserve_box,
    )

    study = small_study()
    region = study.domain.regions[0]
    resource = region.devices.resources[0].model_copy(update={"alpha_p": 0.3934693402873666})
    initial = TubeState(p_mw=(0,), q_mvar=(0,), energy_mwh=0.915)
    region = region.model_copy(
        update={
            "required_reserve_mw": 0.365,
            "initial": initial,
            "devices": region.devices.model_copy(update={"resources": (resource,)}),
        }
    )
    assert study.domain.delivery_policy is not None
    domain = bind_cluster_domain(
        study.domain.model_copy(
            update={
                "regions": (region,),
                "delivery_policy": study.domain.delivery_policy.model_copy(
                    update={"activation_slew_fraction_per_minute": 0.5}
                ),
            }
        )
    )
    event = certify_full_reserve_box(domain, (point_box(initial),), 15, study.terminal)
    before = event.successor.initial[0].p_mw[0]
    after = event.successor.steps[0].endpoints[0].p_mw[0]
    old_cross_state_bound = max(abs(after.high - before.low), abs(before.high - after.low))
    assert old_cross_state_bound > resource.ramp_p_mw  # old sufficient test rejects
    u = event.successor.commands[0][0].p_mw[0]
    for p in (before.low, (before.low + before.high) / 2, before.high):
        assert abs(resource.alpha_p * (u - p)) < resource.ramp_p_mw
    assert event.successor.commands and event.successor.terminal[0].energy_mwh.low > 0.9
