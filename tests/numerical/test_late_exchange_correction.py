"""Check precommitment, actuator lag, ramp, and exact fallback independently of the site."""

from math import nextafter

import pytest

from experiments.optimization_goal.late_exchange_correction import (
    prepare,
    reconstruct,
    replay,
    single,
)
from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.resources.api import (
    actuator_segment_model,
    command_for_actuator_segment,
    renewable_segment_model,
    sample_actuator_segment,
    sample_device_path,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
    TubeResource,
)
from tests.support.path_sampling import renewable_case


def pair():
    wind = renewable_case()[0].resources[0]
    svg = TubeResource(
        resource_id="compensator",
        kind="svg",
        bus="b",
        p=Interval(low=0, high=0),
        q=Interval(low=-1, high=1),
        alpha_p=1,
        ramp_p_mw=0,
        s_mva=1,
    )
    model = MultiDeviceModel(
        resources=(wind, svg),
        alpha_q=0.5,
        aggregate_q_ramp_mvar=0.5,
        step_minutes=1,
        storages=(),
        context_id="two-minute",
    )
    start = MultiDeviceState(p_mw=(1, 0), q_mvar=(0, 0.25), storage_energy_mwh={})
    cmd = TubeCommand(p_mw=start.p_mw, q_mvar=start.q_mvar)
    states = tuple(s.state for s in sample_device_path(model, start, cmd).samples)
    return ((model, model), states, start), cmd


@pytest.mark.parametrize("cut", [45, 55])
@pytest.mark.parametrize("j", [0, 1])
@pytest.mark.parametrize("direction", [-1, 1])
def test_loss_or_revision_preserves_opening_and_recovers(cut, j, direction):
    path, cmd = pair()
    models, basis, terminal = path
    backup = {key[1]: value for key, value in prepare([path], cut).items()}
    assert set(backup) == {0, 1}
    a, b = replay(models, backup, basis[0], cmd, cmd, terminal, cut)
    assert tuple(a) == tuple(b) == basis
    shift = direction / 64
    end, jobs = reconstruct(models, basis[0], basis, terminal, j, j, shift, cut)
    assert jobs[0] == backup[j][0]
    first, second = replay(
        models, backup | {j: jobs}, basis[0], cmd, cmd, terminal, cut
    )
    assert tuple(first[: cut + 1]) == basis[: cut + 1]
    assert single(first[-1], j) == end
    assert first[-1] == second[0] and second[-1] == terminal
    assert len(first) == len(second) == 61
    axis = ("p_mw", "q_mvar")[j]
    initial = getattr(basis[0], axis)[j]
    command = getattr(jobs[1], axis)[0]
    assert initial + (command - initial) * (
        1 - 0.5 ** ((60 - cut) / 60)
    ) == pytest.approx(initial + shift)
    for t, s in enumerate(first[cut:]):
        assert getattr(s, axis)[j] == pytest.approx(initial + shift * t / (60 - cut))
    for t, s in enumerate(second):
        assert getattr(s, axis)[j] == pytest.approx(initial + shift * (60 - t) / 60)


def test_forbid_unreachable_and_changed_terminal():
    (models, basis, terminal), cmd = pair()
    with pytest.raises(ValueError):
        reconstruct(models, basis[0], basis, terminal, 0, 0, 0.25, 55)
    changed = terminal.model_copy(update={"p_mw": (nextafter(1, 2), 0)})
    with pytest.raises(ValueError, match="terminal"):
        replay(models, {}, basis[0], cmd, cmd, changed, 55)
    for d in (0, 61):
        with pytest.raises(ValueError):
            actuator_segment_model(models[0], (0,), d)


def test_joint_actuators_use_one_reactive_ramp_and_preserve_axis_order():
    (models, _, _), _ = pair()
    model = models[0]
    axes = (1, 0)
    start = MultiDeviceState(p_mw=(0, 1), q_mvar=(0, 0), storage_energy_mwh={})
    goal = start.model_copy(update={"q_mvar": (0.125, -0.125)})
    end, cmd = command_for_actuator_segment(model, axes, 60, start, goal)
    assert end == goal
    assert cmd.q_mvar == (0.25, -0.25)
    states = sample_actuator_segment(model, axes, start, cmd, 60)
    assert states[0] == start and states[60] == end
    assert states[30].q_mvar == (0.0625, -0.0625)
    constrained = model.model_copy(update={"aggregate_q_ramp_mvar": 0.2})
    with pytest.raises(ValueError):
        command_for_actuator_segment(constrained, axes, 60, start, goal)
    with pytest.raises(ValueError):
        renewable_segment_model(model, axes, 60)
    for invalid in ((1, 1), (-1,), (2,), (), (True,)):
        with pytest.raises(ValueError):
            actuator_segment_model(model, invalid, 60)
    for duration in (False, True, 0.5):
        with pytest.raises(ValueError):
            actuator_segment_model(model, axes, duration)


def test_nonstorage_hold_cannot_discard_energy_or_use_storage_plant():
    (models, basis, terminal), _ = pair()
    initial = basis[0].model_copy(update={"storage_energy_mwh": {"pcs": 0.25}})
    with pytest.raises(ValueError, match="storage"):
        command_for_actuator_segment(models[0], (0, 1), 60, initial, terminal)
    with pytest.raises(ValueError, match="storage"):
        actuator_segment_model(renewable_case()[0], (1,), 60)
