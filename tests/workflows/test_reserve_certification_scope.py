"""Distinguish deadline adequacy from full call admission and whole-box return."""

from itertools import product

import pytest

from oilfield_energy.modules.resources.api import execute_tube_command, tube_contains
from oilfield_energy.modules.resources.contracts import TubeState
from oilfield_energy.workflows.cluster_execution.api import ClusterSafetyController
from tests.support.cluster_safety import safety_domain


def test_response_support_preflight_does_not_certify_a_common_return():
    domain = safety_domain()
    domain = domain.model_copy(
        update={
            "policy": domain.policy.model_copy(update={"maximum_return_minutes": 1})
        }
    )
    controller = ClusterSafetyController(domain)
    assert controller.reserve_call_ready
    before, plan = controller.states, controller.plan
    with pytest.raises(ValueError, match="search budget"):
        controller.accept_reserve_event()
    assert controller.states == before and controller.plan == plan
    assert controller.minute == 0 and controller.active_event is None
    assert not controller.events


def test_common_return_covers_power_energy_corners_with_the_same_commands():
    controller = ClusterSafetyController(safety_domain())
    event = controller.accept_reserve_event()
    continuation = event.successor
    assert continuation.start_minute == event.end_minute
    assert continuation.commands
    for index, region in enumerate(controller.domain.regions):
        box = continuation.initial[index]
        storage = next(
            j
            for j, resource in enumerate(region.devices.resources)
            if resource.kind == "storage"
        )
        service = event.certificate.regions[index]
        assert box.p_mw[storage] == service.storage_power_mw
        assert box.energy_mwh == service.energy_mwh
        assert box.p_mw[storage].low < 0 < box.p_mw[storage].high
        assert box.energy_mwh.low < box.energy_mwh.high
        for power, energy in product(
            (box.p_mw[storage].low, box.p_mw[storage].high),
            (box.energy_mwh.low, box.energy_mwh.high),
        ):
            active = [p.low for p in box.p_mw]
            active[storage] = power
            state = TubeState(
                p_mw=tuple(active),
                q_mvar=tuple(q.low for q in box.q_mvar),
                energy_mwh=energy,
            )
            for commands, step in zip(
                continuation.commands, continuation.steps, strict=True
            ):
                state = execute_tube_command(region.devices, state, commands[index])
                assert tube_contains(step.endpoints[index], state)
            assert tube_contains(continuation.terminal[index], state)
            assert state.p_mw[storage] == 0
