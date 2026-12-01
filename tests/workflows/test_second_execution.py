"""Both execution authorities persist the same shared subcycle evidence."""

import pytest

from oilfield_energy.modules.resources.api import refine_device_path
from oilfield_energy.workflows.cluster_execution.safety_controller import (
    ClusterSafetyController,
)
from oilfield_energy.workflows.cluster_execution.safety_replay import (
    replay_cluster_safety,
)
from oilfield_energy.workflows.single_execution.api import UnifiedSingleController
from oilfield_energy.modules.power_flow.contracts import PowerInterval as I
from tests.support.cluster_safety import observed, safety_domain
from tests.support.path_sampling import case, network
from oilfield_energy.workflows.single_execution.contracts import (
    UnifiedDomain,
    SingleResearchPolicy,
    SingleForecastEnvelope,
    BoundedBusLoad,
)


def test_cluster_seconds_and_refinement_do_not_advance_control_clock():
    d = safety_domain(reserve=False)
    controller = ClusterSafetyController(d)
    row = controller.advance(observed(d), None)
    assert controller.minute == 1
    assert len(row.simulation) == len(d.regions)
    for region, trace, before, after, command in zip(
        d.regions, row.simulation, row.before, row.after, row.commands, strict=True
    ):
        assert trace.context_id == d.context_id
        assert trace.start_seconds == 0
        assert trace.device.step_seconds == 1
        assert trace.device.samples[0].state == before
        assert trace.device.samples[-1].state == after
        assert len(trace.network) == 61
        assert all(m.status == "certified" for m in trace.network)
        assert (
            refine_device_path(
                region.devices, before, command
            ).maximum_common_energy_error_mwh
            == 0
        )
    assert replay_cluster_safety(controller.evidence()) == 1
    assert controller.minute == 1
    evidence = controller.evidence()
    legacy = evidence.model_copy(
        update={"steps": (row.model_copy(update={"simulation": ()}),)}
    )
    assert replay_cluster_safety(legacy) == 1
    changed_trace = row.simulation[0].model_copy(update={"start_seconds": 1})
    changed_row = row.model_copy(
        update={"simulation": (changed_trace,) + row.simulation[1:]}
    )
    with pytest.raises(ValueError, match="replay differs"):
        replay_cluster_safety(evidence.model_copy(update={"steps": (changed_row,)}))


def test_single_seconds_use_actual_command_and_held_observation():
    model, initial, _ = case()
    from oilfield_energy.modules.resources.contracts import TubeCommand

    forecast = SingleForecastEnvelope(
        loads=(
            BoundedBusLoad(bus="b", p_mw=I(low=2, high=2), q_mvar=I(low=1, high=1)),
        ),
        generation=(),
    )
    d = UnifiedDomain(
        research=SingleResearchPolicy(),
        network=network(),
        devices=model,
        forecasts=(forecast,) * 30,
        terminal_command=TubeCommand(p_mw=(0,), q_mvar=(0,)),
        p_band_mw=0.05,
        q_band_mvar=0.05,
        response_steps=10,
        context_id="analytic",
    )
    controller = UnifiedSingleController(d, initial)
    forecast = d.forecasts[0]
    observation = forecast.model_copy(
        update={
            "loads": tuple(
                load.model_copy(
                    update={
                        "p_mw": I(
                            low=(load.p_mw.low + load.p_mw.high) / 2,
                            high=(load.p_mw.low + load.p_mw.high) / 2,
                        ),
                        "q_mvar": I(
                            low=(load.q_mvar.low + load.q_mvar.high) / 2,
                            high=(load.q_mvar.low + load.q_mvar.high) / 2,
                        ),
                    }
                )
                for load in forecast.loads
            )
        }
    )
    row = controller.advance(
        observation, context_id=d.context_id, target=(2, 1), proposal=None
    )
    trace = row.simulation
    assert trace is not None
    assert len(trace.device.samples) == len(trace.network) == 61
    assert trace.device.samples[0].state == row.before
    assert trace.device.samples[-1].state == row.after
    assert len(controller.steps) == 1
    assert all(m.status == "certified" for m in trace.network)
