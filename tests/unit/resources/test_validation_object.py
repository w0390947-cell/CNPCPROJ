"""Independent analytic trajectory checks; no certificate identity is reused."""

from math import exp, log
import pytest
from oilfield_energy.modules.resources.api import validation_device_path, propagate_device_command
from oilfield_energy.modules.resources.contracts import ValidationObjectSettings, TubeCommand
from tests.support.baseline_study import small_study


def test_independent_linear_energy_matches_cross_zero_analytic_areas():
    region = small_study().domain.regions[0]
    initial = region.initial.model_copy(update={"p_mw": (0.4,)})
    command = TubeCommand(p_mw=(-1.2,), q_mvar=(0,))
    trace = validation_device_path(region.devices, initial, command, ValidationObjectSettings())
    expected = initial.energy_mwh - 0.1 / 60 / 0.95 + 0.1 / 60 * 0.95
    assert trace.states[-1].energy_mwh == pytest.approx(expected, abs=1e-12)
    reference = propagate_device_command(region.devices, initial, command)
    assert trace.states[-1].energy_mwh == pytest.approx(reference.energy_mwh, abs=1e-12)
    assert trace.states[-1].p_mw == pytest.approx(reference.p_mw)
    assert min(s.energy_mwh for s in trace.states) < min(initial.energy_mwh, expected)
    assert not trace.safety_certified


@pytest.mark.parametrize("resolution", [1.0, 0.5, 0.1])
def test_continuous_lag_delay_and_energy_match_closed_form(resolution):
    region = small_study().domain.regions[0]
    command = TubeCommand(p_mw=(0.2,), q_mvar=(0,))
    previous = TubeCommand(p_mw=(0,), q_mvar=(0,))
    settings = ValidationObjectSettings(model="continuous-zoh-rk4-v1", integration_seconds=resolution,
                                        command_delay_seconds=5, time_constant_multiplier=1.2)
    trace = validation_device_path(region.devices, region.initial, command, settings, previous_command=previous)
    tau = -60 / log(0.5) * 1.2
    endpoint = 0.2 * (1 - exp(-55 / tau))
    discharged = 0.2 * (55 - tau * (1 - exp(-55 / tau))) / 3600
    assert trace.states[-1].p_mw[0] == pytest.approx(endpoint, abs=1e-10)
    assert trace.states[-1].energy_mwh == pytest.approx(region.initial.energy_mwh - discharged / 0.95, abs=1e-11)
    assert trace.states[trace.seconds.index(5)].p_mw == (0,)


def test_delayed_object_requires_old_command_and_cannot_claim_same_model():
    region = small_study().domain.regions[0]
    command = TubeCommand(p_mw=(0.2,), q_mvar=(0,))
    with pytest.raises(ValueError, match="previous command"):
        validation_device_path(region.devices, region.initial, command, ValidationObjectSettings(model="continuous-zoh-rk4-v1", command_delay_seconds=1))
    with pytest.raises(ValueError, match="continuous object"):
        validation_device_path(region.devices, region.initial, command, ValidationObjectSettings(eta_charge=0.93))
