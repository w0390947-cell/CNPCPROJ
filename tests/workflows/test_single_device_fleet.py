"""Fleet acceptance cases through the standard single-microgrid control loop."""

import json
import sys

import pytest

from oilfield_energy.bootstrap.adapters.single_interval import IntervalNumericalPorts
from oilfield_energy.modules.dispatch.adapters.interval_scip import solve_intervals
from oilfield_energy.modules.dispatch.contracts import (
    CostRates,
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
from oilfield_energy.modules.studies.contracts import ExternalCycle, ExternalSample, SecondInputPolicy
from oilfield_energy.workflows.single_execution.api import (
    UnifiedSingleController,
    admit_tracking_target,
    device_model_at,
    find_invariant_standby,
    prepare_certified_cycle,
    run_unified_feedback,
    verify_unified_execution,
)
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    FirmGeneration,
    OpeningRenewableAvailability,
    SingleForecastEnvelope,
    SingleResearchPolicy,
    UnifiedDomain,
    UnifiedExecution,
)
from oilfield_energy.workflows.single_execution.network import (
    linear_transition_network_box,
    unified_network_box,
)
from oilfield_energy.workflows.single_execution.standby_tracking import standby_target
from tools.verify_execution_refinement import main as verify_refinement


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


@pytest.mark.parametrize("across_buses", [False, True])
def test_projected_standby_certifies_simultaneous_wind_and_pv_movement(across_buses, monkeypatch):
    wind = resource("wind", "wind", I(low=0, high=2), interval(0), 2)
    if across_buses:
        wind = wind.model_copy(update={"bus": "pcc"})
    devices = model((
        wind,
        resource("pv", "pv", I(low=0, high=2), interval(0), 2),
    ))
    branch = (EnvelopeBranch(parent=0, child=1, r_pu=0.0001, x_pu=0.0002, tap=1, rating_mva=5),)
    network = RadialEnvelope(
        network_id="projected", buses=("pcc", "load") if across_buses else ("load",),
        branches=branch if across_buses else (), slack=0, base_mva=10,
        slack_voltage_pu=1, shunt_q_mvar=(0, 0) if across_buses else (0,),
        voltage_min_pu=0.95, voltage_max_pu=1.05,
        pcc_min_mw=0, pcc_max_mw=5, pf_min=0.95,
    )
    loads = (BoundedBusLoad(bus="load", p_mw=interval(1.25), q_mvar=interval(0)),)
    if across_buses:
        loads = (BoundedBusLoad(bus="pcc", p_mw=interval(0), q_mvar=interval(0)), *loads)
    forecast = SingleForecastEnvelope(
        loads=loads,
        generation=(FirmGeneration(resource_id="wind", minimum_available_mw=0.8),
                    FirmGeneration(resource_id="pv", minimum_available_mw=2)),
    )
    domain = UnifiedDomain(
        version="unified-single-v9", devices=devices, network=network, forecasts=(forecast,) * 2,
        research=SingleResearchPolicy(forecast_interpolation="hold", project_standby_exchange=True),
        opening_renewable_availability={"wind": OpeningRenewableAvailability(start_mw=1, end_mw=0.8)},
        terminal_command=TubeCommand(p_mw=(0.7, 0), q_mvar=(0, 0)),
        p_band_mw=0.05, q_band_mvar=0.05, response_steps=1, context_id=devices.context_id,
    )
    state = MultiDeviceState(p_mw=(1, 0), q_mvar=(0, 0), storage_energy_mwh={})
    nominal = TubeCommand(p_mw=state.p_mw, q_mvar=state.q_mvar)
    plan = standby_target(domain, state, 0, 1, (0.1, 0), nominal, None, 0, True, allow_alternate=True)
    assert plan is not None and plan.tracking is not None
    assert plan.tracking.target_p_mw == 0.1
    assert plan.tracking.standby_goal is not None
    assert plan.tracking.standby_goal.p_mw == pytest.approx((0.8, 0.35), abs=0.001)
    transition = certify_device_transition(device_model_at(domain, 0), plan.initial, plan.commands[0])
    assert not unified_network_box(domain, transition.path, forecast).certified
    path = linear_transition_network_box(domain, transition.initial, transition.endpoint, forecast)
    assert path.certified
    assert path.pcc_p_mw is not None and path.pcc_p_mw.low > 0.09
    observed = forecast.model_copy(update={"generation": (
        FirmGeneration(resource_id="wind", minimum_available_mw=1), forecast.generation[1],
    )})
    assert prepare_certified_cycle(domain, state, plan.initial, 0, plan, observed).path_network == path
    export = point_box(state.model_copy(update={"p_mw": (0.8, 0.6)}))
    assert not linear_transition_network_box(domain, transition.initial, export, forecast).certified
    old_research = domain.research.model_copy(update={"project_standby_exchange": False})
    replayed = standby_target(domain.model_copy(update={"research": old_research}), state, 0, 1,
                             (0.1, 0), nominal, None, 0, True, allow_alternate=True)
    assert replayed is not None and replayed.tracking is not None
    assert replayed.tracking.target_p_mw > 0.3

    requested = (0.06, 0)
    priced = domain.model_copy(update={
        "economic_objective": "purchased_energy",
        "economic_prices_cny_per_mwh": (720.0, 720.0),
        "economic_rates": CostRates(0, 0, 0),
        "research": domain.research.model_copy(update={"certified_economic_candidates": 2}),
    })

    def ordinary(_domain, _initial, _start, _end, _deadline, target, _nominal, **_):
        if target == requested:
            raise ValueError("fixture original target is unavailable")
        return plan.model_copy(update={"tracking": plan.tracking.model_copy(update={
            "standby_goal": None, "target_p_mw": target[0], "target_q_mvar": target[1],
        })})

    module = "oilfield_energy.workflows.single_execution.admission"
    monkeypatch.setattr(f"{module}.certify_tracking_target", ordinary)
    monkeypatch.setattr(f"{module}.standby_target", lambda *args, **kwargs: plan)
    monkeypatch.setattr(f"{module}.admitted_policy_economics",
                        lambda _domain, candidate: (72.0, 0.10) if candidate == plan else (108.0, 0.15))
    admission = admit_tracking_target(priced, state, 0, 1, requested, nominal, "economic", None, 0)
    assert admission.plan == plan
    assert admission.selected_candidate == 1
    assert admission.candidate_purchased_mwh == (None, 0.10, 0.15)


@pytest.mark.parametrize("breach", [False, True])
def test_opening_availability_certifies_only_the_observed_first_minute(breach):
    wind = resource("wind", "wind", I(low=0, high=2), interval(0), 2)
    devices = model((wind,))
    net = RadialEnvelope(
        network_id="opening", buses=("load",), branches=(), slack=0, base_mva=10,
        slack_voltage_pu=1, shunt_q_mvar=(0,), voltage_min_pu=0.95, voltage_max_pu=1.05,
        pcc_min_mw=0, pcc_max_mw=5, pf_min=0.95,
    )
    observed = SingleForecastEnvelope(
        loads=(BoundedBusLoad(bus="load", p_mw=interval(2), q_mvar=interval(0)),),
        generation=(FirmGeneration(resource_id="wind", minimum_available_mw=1),),
    )
    forecast = observed.model_copy(update={
        "generation": (FirmGeneration(resource_id="wind", minimum_available_mw=0.96),),
    })
    domain = UnifiedDomain(
        version="unified-single-v9", network=net, devices=devices, forecasts=(forecast,) * 2,
        research=SingleResearchPolicy(forecast_interpolation="hold", recertify_forecast_excursions=True),
        terminal_command=TubeCommand(p_mw=(0.8,),q_mvar=(0,)), p_band_mw=0.05, q_band_mvar=0.05,
        response_steps=1, context_id=devices.context_id,
    )
    state = MultiDeviceState(p_mw=(1,), q_mvar=(0,), storage_energy_mwh={})
    with pytest.raises(ValueError, match="实际起点"):
        UnifiedSingleController(domain, state)
    bounded = domain.model_copy(update={"opening_renewable_availability": {
        "wind": OpeningRenewableAvailability(start_mw=1, end_mw=0.9),
    }})
    with pytest.raises(ValueError, match="renewable endpoint exceeds"):
        certify_device_transition(device_model_at(bounded, 0), point_box(state), TubeCommand(p_mw=(0.95,), q_mvar=(0,)))
    standby = find_invariant_standby(
        bounded.model_copy(update={"terminal_command": TubeCommand(p_mw=(0.95,), q_mvar=(0,))}),
        state,
    )
    assert standby is not None and standby.terminal_command.p_mw == (0.9,)
    c = UnifiedSingleController(bounded, state)
    cycle = ExternalCycle(start_second=0, bus_ids=("load",), resource_ids=("wind",), policy=SecondInputPolicy(),
                          source="captured_profile_with_native_variation", source_sha256="test",
                          samples=tuple(ExternalSample(load_p_mw=(2,), load_q_mvar=(0,),
                                                       available_mw=(0.985 if breach and k == 5 else 1,))
                                        for k in range(61)))
    row = c.advance(observed, context_id=bounded.context_id, target=(1.2, 0), proposal=None, external=cycle)
    assert not row.simulation.failure and not row.simulation.device.interventions
    assert row.after.p_mw == (0.8,)
    assert device_model_at(bounded, 1).resources[0].endpoint_p_max_mw is None
    assert device_model_at(bounded, 1).resources[0].p.high == 0.96
    if breach:
        assert row.external_continuation == "unproven"
        assert row.first_forecast_excursion.constraint == "opening_availability"
        assert row.first_forecast_excursion.second == 5
    else:
        assert row.external_continuation == "certified"


@pytest.mark.parametrize("wind,pv,svg", [(0, 0, 0), (0, 2, 0), (2, 0, 0), (2, 2, 2)])
def test_fleet_without_storage_uses_standard_minute_feedback(wind, pv, svg, tmp_path, monkeypatch):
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
    evidence = tmp_path / "execution.json"
    report = tmp_path / "refinement.json"
    evidence.write_text(result.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "verify_execution_refinement", "--kind", "single",
        "--input", str(evidence), "--output", str(report),
    ])
    verify_refinement()
    checked = json.loads(report.read_bytes())
    assert checked["passed"]
    assert len(checked["results"]) == len(result.steps)
    assert all(row["endpoint_energy_error_mwh"] == [0, 0, 0] for row in checked["results"])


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
