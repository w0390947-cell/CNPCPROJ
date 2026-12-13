"""Check that a partial renewable correction stays within installed limits."""

from dataclasses import replace
from math import ulp
from types import SimpleNamespace

import numpy as np
import pytest

from oilfield_energy.modules.dispatch.adapters.highs_model import HighsLinearModel
from oilfield_energy.modules.dispatch.contracts import RenewablePlanningRequest, RenewablePlanningTopology
from oilfield_energy.modules.dispatch.highs import solve_segmented_renewable
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import MultiDeviceModel, MultiDeviceState, TubeResource


@pytest.mark.parametrize("certify_enclosure", (False, True))
def test_withdraws_part_of_a_renewable_correction_when_the_held_command_exceeds_rating(
    monkeypatch, certify_enclosure,
):
    device = TubeResource(
        resource_id="wind", bus="load", kind="wind",
        p=PowerInterval(low=0, high=1), q=PowerInterval(low=0, high=0),
        s_mva=1, alpha_p=0.5, ramp_p_mw=1,
    )
    model = MultiDeviceModel(
        resources=(device,), storages=(), alpha_q=1, aggregate_q_ramp_mvar=1,
        step_minutes=1, context_id="partial-renewable-correction",
    )
    initial = MultiDeviceState(p_mw=(0.5,), q_mvar=(0,), storage_energy_mwh={})
    request = RenewablePlanningRequest(
        topology=RenewablePlanningTopology(("pcc", "load"), 0, ((0, (1,)),)),
        installed=model, reference=(initial,) * 121,
        available_lower_mw=((1.0,),) * 121, load_lower_mw=((0.0, 2.0),) * 121,
        seconds=(0, 30, 60, 90, 120), receiving_margin_mw=0.004,
        use_firm_command_limit=False, certify_enclosure=certify_enclosure,
    )

    def optimistic_solution(self, **_):
        assert self.names == [f"active_change:0:{second}" for second in request.seconds]
        return SimpleNamespace(success=True, status=0, x=np.array([0.0, 0.2, 0.2, 0.2, 0.0]))

    monkeypatch.setattr(HighsLinearModel, "solve", optimistic_solution)
    correction = solve_segmented_renewable(request)

    assert correction is not None
    assert correction.additions_at_knots_mw == ((0.0,), (0.1,), (0.1,), (0.1,), (0.0,))
    assert all(device.p.contains(command.p_mw[0]) for command in correction.commands)
    assert correction.left_sample_energy_mwh > 0


def test_revision_preserves_sub_spacing_knots_while_improving_other_devices(monkeypatch):
    device = TubeResource(
        resource_id="wind", bus="load", kind="wind",
        p=PowerInterval(low=0, high=1), q=PowerInterval(low=0, high=0),
        s_mva=1, alpha_p=0.5, ramp_p_mw=1,
    )
    model = MultiDeviceModel(
        resources=(device, device.model_copy(update={"resource_id": "other_wind"})),
        storages=(), alpha_q=1, aggregate_q_ramp_mvar=1,
        step_minutes=1, context_id="renewable-knot-resolution",
    )
    initial = MultiDeviceState(p_mw=(0.5, 0.5), q_mvar=(0, 0), storage_energy_mwh={})
    request = RenewablePlanningRequest(
        topology=RenewablePlanningTopology(("pcc", "load"), 0, ((0, (1,)),)),
        installed=model, reference=(initial,) * 121,
        available_lower_mw=((1.0, 1.0),) * 121, load_lower_mw=((0.0, 2.0),) * 121,
        seconds=(0, 30, 60, 90, 120), receiving_margin_mw=0.004,
        use_firm_command_limit=False, reserve_device_roster=True,
    )
    sub_spacing = 0.75 * ulp(initial.p_mw[0])
    assert initial.p_mw[0] + sub_spacing > initial.p_mw[0]
    solutions = iter((
        np.array([0, 0, 0, 0, 0, 0, 0, 0.01, 0, 0]),
        np.array([0, 0, sub_spacing, 0, 0, 0, 0, 0.05, 0, 0]),
    ))

    def proposed_solution(self, **_):
        return SimpleNamespace(success=True, status=0, x=next(solutions))

    monkeypatch.setattr(HighsLinearModel, "solve", proposed_solution)
    incumbent = solve_segmented_renewable(request)
    assert incumbent is not None
    revised = solve_segmented_renewable(replace(request, replan_second=30, incumbent=incumbent))

    assert revised is not None
    assert revised.additions_at_knots_mw[2] == (0.0, pytest.approx(0.04995999))
    assert revised.commands[0] == incumbent.commands[0]
    assert revised.additions_at_knots_mw[-1] == incumbent.additions_at_knots_mw[-1]
