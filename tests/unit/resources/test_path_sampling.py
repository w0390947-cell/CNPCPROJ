"""Independent triangle areas, exact clock boundaries and nested-grid checks."""

import pytest

from oilfield_energy.modules.resources.api import refine_device_path, sample_device_path
from oilfield_energy.modules.resources.contracts import (
    TubeCommand,
)

from tests.support.path_sampling import case


def test_crossing_energy_and_peak_are_independent_triangle_areas():
    path = sample_device_path(*case())
    assert len(path.samples) == 61
    assert [s.elapsed_seconds for s in path.samples] == list(range(61))
    assert path.zero_crossing_seconds == 30
    # First half-minute: triangle area 0.25 MW min; second half same area.
    assert path.maximum_energy_mwh == pytest.approx(5 + 0.25 * 0.8 / 60)
    assert path.samples[-1].state.energy_mwh == pytest.approx(
        5 + (0.25 * 0.8 - 0.25 / 0.5) / 60
    )
    for sample in path.samples:
        t = sample.elapsed_seconds
        assert sample.state.p_mw[0] == pytest.approx(-1 + t / 30)
        assert sample.state.q_mvar[0] == pytest.approx(t / 120)
        if t <= 30:
            assert sample.state.energy_mwh == pytest.approx(
                5 + 0.8 * (t - t * t / 60) / 3600
            )
    assert path.endpoint_energy_error_mwh == 0


def test_refinement_shared_times_and_nondividing_final_step():
    report = refine_device_path(*case())
    assert [len(t.samples) for t in report.traces] == [61, 121, 241]
    assert report.maximum_common_power_error_mw == 0
    assert report.maximum_common_reactive_error_mvar == 0
    assert report.maximum_common_energy_error_mwh == 0
    path = sample_device_path(*case(), step_seconds=7)
    assert [s.elapsed_seconds for s in path.samples][-2:] == [56, 60]
    assert path.endpoint_energy_error_mwh == 0


@pytest.mark.parametrize("step", [0, -1, True, float("nan"), float("inf"), 0.00001])
def test_invalid_or_unbounded_sampling_rejected(step):
    with pytest.raises(ValueError):
        sample_device_path(*case(), step_seconds=step)


def test_refinement_rejects_non_nested_or_reversed_grids():
    for steps in ((1,), (1, 2), (1, 0.3)):
        with pytest.raises(ValueError):
            refine_device_path(*case(), steps_seconds=steps)


@pytest.mark.parametrize("power", [-1.0, 0.0, 1.0])
def test_constant_power_energy_independent_of_grid(power):
    model, initial, _ = case()
    initial = initial.model_copy(update={"p_mw": (power,)})
    command = TubeCommand(p_mw=(power,), q_mvar=(0,))
    report = refine_device_path(model, initial, command)
    delta = (-power / 0.5 if power >= 0 else -power * 0.8) / 60
    for path in report.traces:
        assert path.samples[-1].state.energy_mwh == pytest.approx(5 + delta)
        assert path.zero_crossing_seconds is None
        assert path.endpoint_energy_error_mwh == 0


def test_interior_zero_crossing_rounding_does_not_invalidate_the_trace():
    model, state, _ = case()
    model = model.model_copy(
        update={"resources": (model.resources[0].model_copy(update={"alpha_p": 1.0}),)}
    )
    path = sample_device_path(model, state, TubeCommand(p_mw=(1e-18,), q_mvar=(0,)))
    assert path.zero_crossing_seconds is not None
    assert 0 < path.zero_crossing_seconds < 60
