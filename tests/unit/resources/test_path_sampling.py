"""Independent triangle areas, exact clock boundaries and nested-grid checks."""

from fractions import Fraction
from math import nextafter

import pytest

from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    device_response,
    held_command_for_endpoint,
    point_box,
    refine_device_path,
    sample_device_path,
    sample_device_power,
    sample_renewable_segment,
    subcycle_response_factor,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)

from tests.support.path_sampling import case, renewable_case


@pytest.mark.parametrize("step", [0.7, 1, 7.5, 15, 80])
@pytest.mark.parametrize("factory", [case, renewable_case])
def test_power_only_samples_match_checked_path(factory, step):
    inputs = factory()
    full = sample_device_path(*inputs, step_seconds=step)
    endpoint, sampled = sample_device_power(*inputs, step_seconds=step)
    assert endpoint == full.samples[-1].state
    assert sampled == tuple((s.state.p_mw, s.state.q_mvar) for s in full.samples[:-1])


def test_power_sampling_rechecks_device_limits_with_warm_cache() -> None:
    model, initial, command = renewable_case()
    sample_device_power(model, initial, command, step_seconds=15)
    wind, storage = model.resources
    limited = wind.model_copy(update={"s_mva": 1.0})
    changed = model.model_copy(update={"resources": (limited, storage)})
    with pytest.raises(ValueError, match="device path capability"):
        sample_device_power(changed, initial, command, step_seconds=15)


def test_response_settling_including_adjacent_binary_values() -> None:
    for opening in (Fraction(-2, 3), Fraction(0), Fraction(1, 4)):
        for target in (0.0, 0.25, -0.125):
            for alpha in (0.25, 0.3934693402873666, 1.0):
                y = (1 - Fraction(alpha)) * opening + Fraction(alpha) * Fraction(target)
                distance = abs(y - Fraction(target))
                limit = float(distance)
                for resolution in (nextafter(limit, 0), limit, nextafter(limit, 1)):
                    expected = Fraction(target) if distance <= Fraction(resolution) else y
                    assert device_response(opening, target, alpha, resolution) == expected


def test_identical_power_values_with_different_device_limits() -> None:
    model, initial, command = renewable_case()
    box = point_box(initial)
    reference = certify_device_transition(model, box, command)
    wind, storage = model.resources
    for updates in ({"s_mva": 1.0}, {"q_over_p": nextafter(0.3, 0.0)}):
        changed = model.model_copy(update={"resources": (wind.model_copy(update=updates), storage)})
        with pytest.raises(ValueError, match="device path capability"):
            certify_device_transition(changed, box, command)
        assert certify_device_transition(model, box, command) == reference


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


def test_full_minute_hold_reproduces_original_response_exactly():
    alpha = 0.3934693402873666
    assert subcycle_response_factor(alpha, 60) == alpha
    source, _, _ = renewable_case()
    wind = source.resources[0].model_copy(update={"alpha_p": alpha})
    model = MultiDeviceModel(
        resources=(wind,), alpha_q=alpha, aggregate_q_ramp_mvar=0.9,
        step_minutes=1, storages=(), context_id="whole-minute",
    )
    start = MultiDeviceState(p_mw=(0.0,), q_mvar=(0.0,), storage_energy_mwh={})
    command = TubeCommand(p_mw=(1.0,), q_mvar=(0.125,))
    trace = sample_device_path(model, start, command)
    assert sample_renewable_segment(model, (0,), start, command, 60) == tuple(
        sample.state for sample in trace.samples
    )


def test_renewable_held_segment_scales_lag_and_samples_its_integer_clock():
    source, _, _ = renewable_case()
    model = MultiDeviceModel(
        resources=(source.resources[0],),
        alpha_q=0.5,
        aggregate_q_ramp_mvar=1.0,
        step_minutes=1,
        storages=(),
        context_id="six-second-held-wind",
    )
    start = MultiDeviceState(p_mw=(1.0,), q_mvar=(0.1,), storage_energy_mwh={})
    command = TubeCommand(p_mw=(1.5,), q_mvar=(0.2,))
    samples = sample_renewable_segment(model, (0,), start, command, 6)
    alpha = 1 - 0.5 ** (6 / 60)
    assert len(samples) == 7
    assert samples[0] == start
    for second, sample in enumerate(samples):
        assert sample.p_mw == pytest.approx(
            (1.0 + alpha * 0.5 * second / 6,), rel=0, abs=1e-12
        )
        assert sample.q_mvar == pytest.approx(
            (0.1 + alpha * 0.1 * second / 6,), rel=0, abs=1e-12
        )
    limited = model.model_copy(
        update={
            "resources": (model.resources[0].model_copy(update={"ramp_p_mw": 0.1}),)
        }
    )
    with pytest.raises(ValueError, match="P movement exceeds cycle budget"):
        sample_renewable_segment(limited, (0,), start, command, 6)


@pytest.mark.parametrize(("opening", "boundary"), ((0.7722081373126133, 0.0), (4.9, 5.0)))
def test_held_inverse_uses_a_legal_boundary_only_when_the_endpoint_is_identical(opening, boundary):
    alpha = subcycle_response_factor(0.3934693402873666, 4)
    endpoint = float(device_response(Fraction(opening), boundary, alpha, 1e-12))
    inverse = held_command_for_endpoint(opening, endpoint, alpha, 1e-12)
    assert inverse < 0 or inverse > 5
    assert held_command_for_endpoint(
        opening, endpoint, alpha, 1e-12, command_bounds=(0, 5),
    ) == boundary

    beyond = -0.01 if boundary == 0 else 5.01
    unreachable = float(device_response(Fraction(opening), beyond, alpha, 1e-12))
    inverse = held_command_for_endpoint(opening, unreachable, alpha, 1e-12, command_bounds=(0, 5))
    assert inverse < 0 or inverse > 5
