"""Exercise actual P/Q settling after linear dispatch near a sloping wind capability."""

import pytest

from oilfield_energy.modules.dispatch.contracts import CommandNetworkResponse, LinearDispatchInput
from oilfield_energy.modules.dispatch.highs import solve_linear_dispatch
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import certify_device_transition, point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceModel, MultiDeviceState, TubeCommand, TubeResource


@pytest.mark.parametrize("sign", [-1, 1])
def test_wind_reactive_channel_settles_before_active_channel(sign):
    wind = TubeResource(
        resource_id="wind", bus="root", kind="wind", p=PowerInterval(low=0, high=1.001),
        q=PowerInterval(low=-1, high=1), s_mva=2, q_over_p=0.3, alpha_p=0.4, ramp_p_mw=0.5,
    )
    model = MultiDeviceModel(
        resources=(wind,), storages=(), alpha_q=0.4, aggregate_q_ramp_mvar=0.5, step_minutes=1,
        settling_resolution=0.0002, context_id="wind-test",
    )
    state = MultiDeviceState(p_mw=(1,), q_mvar=(sign * 0.3,), storage_energy_mwh={})
    response = CommandNetworkResponse(
        intercept=(3, 0, 1), rows=((-1, -sign), (0, 0), (0, 0)), slack_index=0, bus_count=1,
        branch_ratings_mva=(), voltage_min_pu=0.95, voltage_max_pu=1.05, pcc_min_mw=0,
        pcc_max_mw=4, power_factor_minimum=0.9,
    )
    before = TubeCommand(p_mw=state.p_mw, q_mvar=state.q_mvar)
    old = TubeCommand(p_mw=(1.001,), q_mvar=(sign * 0.3002999,))
    with pytest.raises(ValueError, match="device path capability"):
        certify_device_transition(model, point_box(state), old)
    command = solve_linear_dispatch(LinearDispatchInput(model, model, state, before, response, 0, 0))
    assert command.p_mw == pytest.approx(old.p_mw)
    assert 0.3 < sign * command.q_mvar[0] < 0.3002999
    proof = certify_device_transition(model, point_box(state), command)
    assert proof.endpoint.p_mw[0].high < command.p_mw[0]
    assert proof.endpoint.q_mvar[0].low == proof.endpoint.q_mvar[0].high == command.q_mvar[0]
