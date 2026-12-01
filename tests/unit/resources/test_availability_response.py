"""Independent capability-drop and recovery bounds under a held command."""

import pytest
from oilfield_energy.modules.resources.api import (
    execute_available_path,
    sample_device_path,
    refine_available_path,
)
from tests.support.path_sampling import renewable_case


def test_forced_drop_and_recovery_cannot_jump_to_original_plan():
    model, state, command = renewable_case()
    availability = tuple((0.2 if 20 <= k < 30 else 2, 4) for k in range(61))
    trace = execute_available_path(model, state, command, availability)
    assert trace.samples[19].state.p_mw[0] == 1
    assert trace.samples[20].state.p_mw[0] == 0.2
    assert trace.samples[20].state.q_mvar[0] <= 0.06
    assert trace.samples[30].state.p_mw[0] <= 0.21
    assert trace.samples[-1].state.p_mw[0] < 1
    assert all(s.state.energy_mwh == 5 for s in trace.samples)
    assert any(x.forced_drop_mw == pytest.approx(0.8) for x in trace.interventions)
    for k in range(30, 61):
        assert (
            trace.samples[k].state.p_mw[0] - trace.samples[k - 1].state.p_mw[0]
            <= 0.01 + 1e-14
        )
    assert trace.response_model == "availability-limited-v1"


def test_unconstrained_response_preserves_the_original_trajectory():
    model, state, command = renewable_case()
    assert (
        execute_available_path(model, state, command, ((2, 4),) * 61).samples
        == sample_device_path(model, state, command).samples
    )


@pytest.mark.parametrize("step", [5, 10])
def test_coarse_response_scales_ramps_and_replays_the_recorded_forcing(step):
    model, state, command = renewable_case()
    availability = tuple((0.2 if 20 <= t < 30 else 2, 4) for t in range(0, 61, step))
    trace = execute_available_path(model, state, command, availability, step_seconds=step)
    recovery = trace.samples[30 // step].state.p_mw[0] - 0.2
    expected = min(0.6 * step / 60, (1 - 0.5 ** (step / 60)) * 0.8)
    assert recovery == pytest.approx(expected)
    check = refine_available_path(model, state, command, availability, forcing_step_seconds=step)
    assert all(t.samples[-1].state == trace.samples[-1].state for t in check.traces)


def test_refinement_keeps_forcing_and_recovery_clock_fixed():
    model, state, command = renewable_case()
    availability = tuple((0.2 if 20 <= k < 30 else 2, 4) for k in range(61))
    result = refine_available_path(model, state, command, availability)
    assert [len(t.samples) for t in result.traces] == [61, 121, 241]
    assert result.maximum_common_power_error_mw == 0
    assert result.maximum_common_reactive_error_mvar == 0
    assert result.maximum_common_energy_error_mwh <= 1e-12
    assert all(t.endpoint_energy_error_mwh <= 1e-12 for t in result.traces)
