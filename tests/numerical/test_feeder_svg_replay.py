"""Boundary cases of the offline SVG dispatch and two-minute restoration."""

import pytest

from oilfield_energy.modules.resources.contracts import MultiDeviceModel, MultiDeviceState, TubeCommand
from experiments.optimization_goal.feeder_svg_replay import distribute, nominal_q, recoverable_move, restore_path
from tests.support.path_sampling import case


def svg_model(ramp=1.):
    template, _, _ = case()
    device = template.resources[0].model_copy(update={"kind": "svg", "resource_id": "svg"})
    return MultiDeviceModel(resources=(device,), alpha_q=.3934693402873666,
                            aggregate_q_ramp_mvar=ramp, step_minutes=1.,
                            storages=(), context_id="test")


def test_saturated_share_is_redistributed_with_sign():
    assert distribute({3: .25, 5: 1.}, -1.) == {3: -.25, 5: -.75}
    assert distribute({3: 0., 5: .125}, 2.) == {3: 0., 5: .125}


@pytest.mark.parametrize("goal", [0., -.01, .125])
def test_second_command_snaps_to_exact_boundary(goal):
    model = svg_model()
    state = MultiDeviceState(p_mw=(0.,), q_mvar=(.1,), storage_energy_mwh={})
    for _ in range(2):
        _, path = restore_path(model, (0,), state, (goal,))
        assert path.samples[0].state == state
        state = path.samples[-1].state
    assert state.q_mvar == (goal,)


def test_recovery_cannot_bypass_ramp():
    state = MultiDeviceState(p_mw=(0.,), q_mvar=(.1,), storage_energy_mwh={})
    with pytest.raises(ValueError, match="Q aggregate"):
        restore_path(svg_model(.01), (0,), state, (0.,))


def test_svg_correction_scales_back_to_preserve_the_next_scheduled_command():
    model = svg_model()
    axes = (0,)
    opening = MultiDeviceState(p_mw=(0.,), q_mvar=(0.,), storage_energy_mwh={})
    released = TubeCommand(p_mw=(0.,), q_mvar=(.4,))
    following = TubeCommand(p_mw=(0.,), q_mvar=(.9,))
    desired = TubeCommand(p_mw=(0.,), q_mvar=(-1.,))
    reference = nominal_q(model, axes, opening.q_mvar, released)
    target = nominal_q(model, axes, reference, following)
    chosen, path = recoverable_move(model, axes, opening, released, reference, desired, following)
    assert desired.q_mvar[0] < chosen.q_mvar[0] < released.q_mvar[0]
    command, recovered = restore_path(model, axes, path.samples[-1].state, target)
    assert -1 <= command.q_mvar[0] <= 1
    assert recovered.samples[-1].state.q_mvar == pytest.approx(target, abs=1e-15)
