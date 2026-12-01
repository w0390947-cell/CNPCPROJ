"""Fleet acceptance cases through the standard single-microgrid control loop."""

import pytest

from oilfield_energy.bootstrap.adapters.single_interval import IntervalNumericalPorts
from oilfield_energy.modules.dispatch.adapters.interval_scip import solve_intervals
from oilfield_energy.modules.dispatch.contracts import (
    IntervalBranch,
    IntervalDispatchInput,
    IntervalRenewable,
    IntervalSvg,
)
from oilfield_energy.modules.power_flow.contracts import EnvelopeBranch, RadialEnvelope
from oilfield_energy.modules.power_flow.contracts import PowerInterval as I
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    execute_tube_command,
    point_box,
    refine_available_path,
    sample_device_path,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
    TubeResource,
    TubeStorage,
)
from oilfield_energy.workflows.single_execution.api import (
    run_unified_feedback,
    verify_unified_execution,
)
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    FirmGeneration,
    SingleForecastEnvelope,
    SingleResearchPolicy,
    UnifiedDomain,
    UnifiedExecution,
)


def interval(value):
    return I(low=value, high=value)


def resource(key, kind, p, q, s):
    return TubeResource(
        resource_id=key,
        bus="load",
        kind=kind,
        p=p,
        q=q,
        s_mva=s,
        alpha_p=1,
        ramp_p_mw=2,
    )


def model(resources, storages=()):
    return MultiDeviceModel(
        resources=resources,
        alpha_q=1,
        aggregate_q_ramp_mvar=2,
        step_minutes=1,
        storages=storages,
        context_id="fleet-fixture",
    )


@pytest.mark.parametrize("wind,pv,svg", [(0, 0, 0), (0, 2, 0), (2, 0, 0), (2, 2, 2)])
def test_fleet_without_storage_uses_standard_minute_feedback(wind, pv, svg):
    network = RadialEnvelope(
        network_id="fleet-fixture",
        buses=("pcc", "load"),
        branches=(
            EnvelopeBranch(
                parent=0, child=1, r_pu=0.0001, x_pu=0.0002, tap=1, rating_mva=10
            ),
        ),
        slack=0,
        base_mva=10,
        slack_voltage_pu=1,
        shunt_q_mvar=(0, 0),
        voltage_min_pu=0.95,
        voltage_max_pu=1.05,
        pcc_min_mw=0,
        pcc_max_mw=5,
        pf_min=0.95,
    )
    renewables = tuple(
        resource(f"{kind}-{i}", kind, I(low=0, high=0.25), interval(0), 0.25)
        for kind, count in (("wind", wind), ("pv", pv))
        for i in range(count)
    )
    svgs = tuple(
        resource(f"svg-{i}", "svg", interval(0), I(low=0, high=0.22), 0.22)
        for i in range(svg)
    )
    devices = model((*renewables, *svgs))
    load_q = 0.7 if svg else 0.1
    forecast = SingleForecastEnvelope(
        loads=(
            BoundedBusLoad(bus="pcc", p_mw=interval(0), q_mvar=interval(0)),
            BoundedBusLoad(bus="load", p_mw=interval(2), q_mvar=interval(load_q)),
        ),
        generation=tuple(
            FirmGeneration(resource_id=r.resource_id, minimum_available_mw=0.25)
            for r in renewables
        ),
    )
    inputs = IntervalDispatchInput(
        buses=network.buses,
        pcc="pcc",
        base_mva=10,
        branches=(IntervalBranch("pcc", "load", 0.0001, 0.0002, 1, 10),),
        storage=(),
        renewables=tuple(
            IntervalRenewable(r.resource_id, r.bus, (0.25,), apparent_mva=r.s_mva)
            for r in renewables
        ),
        svgs=tuple(IntervalSvg(r.resource_id, r.bus, 0, 0.22, 0.22) for r in svgs),
        p_load_mw=((0, 2),),
        q_load_mvar=((0, load_q),),
        purchase_price=(400,),
        step_minutes=3,
        min_voltage_pu=0.95,
        max_voltage_pu=1.05,
        pcc_max_mw=5,
        min_power_factor=0.95,
        storage_throughput_price=25,
        solver_seconds=10,
    )
    solution = solve_intervals(inputs)
    assert solution.storage_energy_mwh == {}
    assert set(solution.wind_pv_mw) == {r.resource_id for r in renewables}
    assert all(solution.resource_q_mvar[r.resource_id][0] > 0.15 for r in svgs)
    p = tuple(0.2 for _ in renewables) + tuple(0.0 for _ in svgs)
    q = tuple(0.0 for _ in renewables) + tuple(0.2 for _ in svgs)
    terminal = TubeCommand(p_mw=p, q_mvar=q)
    initial = MultiDeviceState(p_mw=p, q_mvar=q, storage_energy_mwh={})
    domain = UnifiedDomain(
        version="unified-single-v9",
        devices=devices,
        network=network,
        research=SingleResearchPolicy(allocation_search_budget=1),
        forecasts=(forecast,) * 3,
        terminal_command=terminal,
        p_band_mw=0.05,
        q_band_mvar=0.05,
        response_steps=1,
        context_id=devices.context_id,
    )
    ports = IntervalNumericalPorts(domain, inputs, "fixture")
    target = solution.pcc_p_mw[0], solution.pcc_q_mvar[0]

    result = run_unified_feedback(
        domain,
        initial,
        total_steps=3,
        update_steps=3,
        initial_target=target,
        observe=lambda _: forecast,
        propose=ports.propose,
    )
    assert result.status == "passed", result.reason
    assert result.target_admissions[0].accepted, result.target_admissions[0].reason
    assert result.tracking_status == "passed"
    assert all(step.after.storage_energy_mwh == {} for step in result.steps)
    assert result.economic_proposals[0].result.storage_energy_by_id_mwh == {}
    verify_unified_execution(
        UnifiedExecution.model_validate_json(result.model_dump_json())
    )


def test_storage_is_integrated_independently_through_a_sign_reversal():
    first = resource("a", "storage", I(low=-1, high=1), interval(0), 1)
    second = resource("b", "storage", I(low=-1, high=1), interval(0), 1)
    models = (
        TubeStorage(
            resource_id="b",
            energy_mwh=I(low=0, high=3),
            eta_charge=0.8,
            eta_discharge=0.9,
        ),
        TubeStorage(
            resource_id="a",
            energy_mwh=I(low=0, high=2),
            eta_charge=0.5,
            eta_discharge=0.5,
        ),
    )
    devices = model((first, second), models)
    initial = MultiDeviceState(
        p_mw=(1, -1), q_mvar=(0, 0), storage_energy_mwh={"a": 1, "b": 2}
    )
    command = TubeCommand(p_mw=(-1, 1), q_mvar=(0, 0))
    proof = certify_device_transition(devices, point_box(initial), command)
    actual = execute_tube_command(devices, initial, command)
    assert sum(initial.p_mw) == sum(actual.p_mw) == 0
    assert actual.storage_energy_mwh == pytest.approx(
        {"a": 1 + (0.5 - 1 / 0.5) / 240, "b": 2 + (0.8 - 1 / 0.9) / 240}
    )
    assert proof.path.storage_energy_mwh["a"].low <= 1 - 1 / 120
    assert proof.path.storage_energy_mwh["b"].high >= 2 + 0.8 / 240
    samples = sample_device_path(devices, initial, command)
    assert samples.samples[-1].state == actual
    assert all(e.zero_crossing_seconds == 30 for e in samples.storage.values())
    refined = refine_available_path(devices, initial, command, ((0.0, 0.0),) * 61)
    assert refined.maximum_common_energy_error_mwh <= 1e-15
    assert set(refined.traces[0].storage) == {"a", "b"}
    with pytest.raises(ValueError, match="storage energy axes differ"):
        certify_device_transition(
            devices,
            point_box(initial.model_copy(update={"storage_energy_mwh": {"a": 1}})),
            command,
        )
