"""Check shared cluster constraints with a lossless two-PCC reference case."""

from dataclasses import replace
from math import acos, hypot, tan

import pytest

from oilfield_energy.bootstrap.adapters import cluster_fleet, single_interval
from oilfield_energy.bootstrap.adapters.cluster_fleet import run_cluster_fleet_feedback
from oilfield_energy.modules.dispatch.scip import solve_distributed_cluster_intervals
from oilfield_energy.bootstrap.adapters.single_interval import IntervalNumericalPorts
from oilfield_energy.runtime.algorithm_trace import AlgorithmTrace
from oilfield_energy.modules.dispatch.adapters.interval_conic_start import IntervalConicStart
from oilfield_energy.modules.dispatch.adapters.interval_scip import (
    solve_cluster_intervals,
    solve_intervals,
)
from oilfield_energy.modules.dispatch.contracts import (
    ClusterIntervalDispatchInput,
    ClusterIntervalObjective,
    ComputationQualityPolicy,
    IntervalBranch,
    IntervalDispatchInput,
    IntervalLoadMargin,
    IntervalNetworkReserve,
    IntervalNoSolution,
    IntervalPccTarget,
    IntervalRenewable,
    IntervalStorage,
    IntervalSvg,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.power_flow.contracts import (
    EnvelopeBranch,
    PowerInterval,
    PowerFactorEnvelopeFailure,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
    TubeResource,
    TubeStorage,
)
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    ForecastReplan,
    replay_cluster_safety,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterRegionDomain,
    ClusterSafetyDomain,
    ClusterSafetyPolicy,
    ClusterSafetyStep,
)
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    FirmGeneration,
    SingleForecastEnvelope,
    SingleResearchPolicy,
    UnifiedDomain,
)


def test_joint_voltage_budget_changes_the_network_solution_without_relabelling_cost(monkeypatch):
    accepted = []
    submit = IntervalConicStart.submit

    def observe(start, model, deadline):
        result = submit(start, model, deadline)
        accepted.append(result)
        return result

    monkeypatch.setattr(IntervalConicStart, "submit", observe)
    region = IntervalDispatchInput(
        buses=("pcc", "load"), pcc="pcc", base_mva=10,
        branches=(IntervalBranch("pcc", "load", 0.05, 0.1, 1, 10),),
        storage=(), renewables=(), p_load_mw=((0, 2),), q_load_mvar=((0, 0),),
        purchase_price=(100,), step_minutes=15, min_voltage_pu=0.95, max_voltage_pu=1.05,
        pcc_max_mw=10, min_power_factor=0.8, storage_throughput_price=0, solver_seconds=5,
        svgs=(IntervalSvg("svg", "load", -2, 2, 2),),
    )
    request = ClusterIntervalDispatchInput(
        regions=(("a", region), ("b", region)), pcc_max_mw=20, min_power_factor=0.8, solver_seconds=5,
        objective=ClusterIntervalObjective("loss"),
    )
    loss_only = solve_cluster_intervals(request, feasibility_start=True)
    constrained = solve_cluster_intervals(
        replace(request, objective=ClusterIntervalObjective("loss", 0.005)), feasibility_start=True,
    )
    assert constrained.regions["a"].resource_q_mvar["svg"][0] > loss_only.regions["a"].resource_q_mvar["svg"][0] + 0.5
    assert constrained.objective_cny == pytest.approx(sum(
        row.pcc_p_mw[0] * 25 for row in constrained.regions.values()
    ))
    assert constrained.objective_cny > loss_only.objective_cny
    assert accepted == [True, True]
    with pytest.raises(IntervalNoSolution, match="infeasible"):
        solve_cluster_intervals(replace(
            request, min_power_factor=1.0, objective=ClusterIntervalObjective("loss", 0.001),
        ))


def test_joint_dispatch_keeps_storage_identities_and_both_cluster_limits():
    first = IntervalDispatchInput(
        buses=("pcc",),
        pcc="pcc",
        base_mva=10,
        branches=(),
        storage=tuple(
            IntervalStorage(key, "pcc", 0.5, 0, 0.5, 0.25, 1, 1, terminal_mwh=0.25)
            for key in ("pcs-a", "pcs-b")
        ),
        renewables=(),
        p_load_mw=((2,), (4,)),
        q_load_mvar=((1,), (1,)),
        purchase_price=(100, 500),
        step_minutes=15,
        min_voltage_pu=0.95,
        max_voltage_pu=1.05,
        pcc_max_mw=6,
        min_power_factor=0.8,
        storage_throughput_price=0,
        solver_seconds=5,
        svgs=(IntervalSvg("svg", "pcc", 0, 0.9, 0.9),),
    )
    second = replace(
        first,
        p_load_mw=((2,), (2,)),
        q_load_mvar=((0.6,), (0.6,)),
        storage=(),
        svgs=(),
    )
    request = ClusterIntervalDispatchInput(
        regions=(("first", first), ("second", second)),
        pcc_max_mw=5,
        min_power_factor=0.99,
        solver_seconds=5,
    )

    result = solve_cluster_intervals(request)

    a, b = result.regions["first"], result.regions["second"]
    assert a.pcc_p_mw == pytest.approx((3, 3), abs=1e-6)
    assert b.pcc_p_mw == pytest.approx((2, 2), abs=1e-6)
    assert set(a.storage_energy_mwh) == {"pcs-a", "pcs-b"}
    for energy in a.storage_energy_mwh.values():
        assert energy == pytest.approx((0.375, 0.25), abs=1e-6)
    for q_a, q_b in zip(a.pcc_q_mvar, b.pcc_q_mvar, strict=True):
        assert abs(q_a + q_b) <= 5 * tan(acos(0.99)) + 1e-6
    assert result.objective_cny == pytest.approx(750, abs=1e-6)

    margin = (IntervalLoadMargin(0.05, 0.01),) * 2
    uncertain = replace(
        request,
        regions=tuple((name, replace(region, load_margin=margin)) for name, region in request.regions),
        pcc_max_mw=5.1,
    )
    with pytest.raises(ValueError, match="returned no solution \\(infeasible\\)"):
        solve_cluster_intervals(uncertain)
    relaxed = solve_cluster_intervals(replace(uncertain, min_power_factor=0.985))
    for period in range(2):
        p = sum(region.pcc_p_mw[period] for region in relaxed.regions.values())
        q = sum(region.pcc_q_mvar[period] for region in relaxed.regions.values())
        assert p + 0.1 <= 5.1 + 1e-6
        assert abs(q) + 0.02 <= (p - 0.1) * tan(acos(0.985)) + 1e-6

    declared = solve_intervals(replace(
        second, svgs=(IntervalSvg("svg", "pcc", 0, 0.9, 0.9),),
        pcc_target=IntervalPccTarget(2, 0.2),
    ))
    assert declared.pcc_p_mw == pytest.approx((2, 2), abs=1e-6)
    assert declared.pcc_q_mvar == pytest.approx((0.2, 0.2), abs=1e-6)
    assert declared.resource_q_mvar["svg"] == pytest.approx((0.4, 0.4), abs=1e-6)

    with pytest.raises(ValueError, match="returned no solution \\(infeasible\\)"):
        solve_cluster_intervals(replace(request, pcc_max_mw=4.9))
    with pytest.raises(ValueError, match="joint interval clock"):
        solve_cluster_intervals(
            replace(
                request,
                regions=(("first", first), ("second", replace(second, step_minutes=5))),
            )
        )


def test_joint_power_factor_does_not_count_extra_relaxed_line_losses():
    first = IntervalDispatchInput(
        buses=("pcc", "end"), pcc="pcc", base_mva=10,
        branches=(IntervalBranch("pcc", "end", 0.2, 0, 1, 5),),
        storage=(), renewables=(), p_load_mw=((0.5, 0),), q_load_mvar=((0.2, 0),),
        purchase_price=(100,), step_minutes=15, min_voltage_pu=0.95,
        max_voltage_pu=1.05, pcc_max_mw=4, min_power_factor=0.95,
        storage_throughput_price=0, solver_seconds=5,
        load_margin=(IntervalLoadMargin(0, 0),),
    )
    second = replace(first, p_load_mw=((1, 0),), q_load_mvar=((0, 0),))
    request = ClusterIntervalDispatchInput(
        regions=(("first", first), ("second", second)), pcc_max_mw=5,
        min_power_factor=0.9, solver_seconds=5,
    )
    relaxed_first = solve_intervals(replace(first, load_margin=()))
    assert relaxed_first.pcc_p_mw[0] > first.p_load_mw[0][0]
    with pytest.raises(ValueError, match="returned no solution \\(infeasible\\)"):
        solve_cluster_intervals(request)


@pytest.fixture
def cluster_model():
    def point(value: float) -> PowerInterval:
        return PowerInterval(low=value, high=value)

    network = RadialEnvelope(
        network_id="joint-execution-reference",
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
        pcc_max_mw=6,
        pf_min=0.95,
    )
    ports, regions = [], []
    for name, keys in (("first", ("pcs-a", "pcs-b")), ("second", ())):
        storage = tuple(
            IntervalStorage(key, "load", 0.25, 0, 0.5, 0.25, 1, 1) for key in keys
        )
        resources = (
            TubeResource(
                resource_id="wind",
                bus="load",
                kind="wind",
                p=PowerInterval(low=0, high=0.2),
                q=point(0),
                s_mva=0.2,
                alpha_p=1,
                ramp_p_mw=1,
            ),
            TubeResource(
                resource_id="pv",
                bus="load",
                kind="pv",
                p=PowerInterval(low=0, high=0.2),
                q=point(0),
                s_mva=0.2,
                alpha_p=1,
                ramp_p_mw=1,
            ),
            *tuple(
                TubeResource(
                    resource_id=key,
                    bus="load",
                    kind="storage",
                    p=PowerInterval(low=-0.25, high=0.25),
                    q=point(0),
                    s_mva=0.25,
                    alpha_p=1,
                    ramp_p_mw=1,
                )
                for key in keys
            ),
        )
        devices = MultiDeviceModel(
            resources=resources,
            alpha_q=1,
            aggregate_q_ramp_mvar=1,
            step_minutes=1,
            storages=tuple(
                TubeStorage(
                    resource_id=key,
                    energy_mwh=PowerInterval(low=0, high=0.5),
                    eta_charge=1,
                    eta_discharge=1,
                )
                for key in keys
            ),
            context_id=name,
        )
        loads = SingleForecastEnvelope(
            loads=(
                BoundedBusLoad(bus="pcc", p_mw=point(0), q_mvar=point(0)),
                BoundedBusLoad(bus="load", p_mw=point(2), q_mvar=point(0.1)),
            ),
            generation=tuple(
                FirmGeneration(resource_id=key, minimum_available_mw=0.2)
                for key in ("wind", "pv")
            ),
        )
        terminal = TubeCommand(
            p_mw=(0.2, 0.2, *(0.0 for _ in keys)), q_mvar=(0.0,) * len(resources)
        )
        state = MultiDeviceState(
            p_mw=terminal.p_mw,
            q_mvar=terminal.q_mvar,
            storage_energy_mwh={key: 0.25 for key in keys},
        )
        region_forecast = ClusterForecast(
            load_p_mw=(point(0), point(2)),
            load_q_mvar=(point(0), point(0.1)),
            available_mw=terminal.p_mw,
        )
        regions.append(
            ClusterRegionDomain(
                region=name,
                devices=devices,
                network=network,
                forecasts=(region_forecast,) * 2,
                initial=state,
                required_reserve_mw=0,
                recovery_deadline_minute=0,
            )
        )
        local = UnifiedDomain(
            version="unified-single-v9",
            research=SingleResearchPolicy(),
            devices=devices,
            network=network,
            forecasts=(loads,) * 2,
            terminal_command=terminal,
            p_band_mw=0.05,
            q_band_mvar=0.05,
            response_steps=1,
            context_id=name,
        )
        inputs = IntervalDispatchInput(
            buses=network.buses,
            pcc="pcc",
            base_mva=10,
            branches=(IntervalBranch("pcc", "load", 0.0001, 0.0002, 1, 10),),
            storage=storage,
            renewables=tuple(
                IntervalRenewable(key, "load", (0.2, 0.2), apparent_mva=0.2)
                for key in ("wind", "pv")
            ),
            p_load_mw=((0, 2),) * 2,
            q_load_mvar=((0, 0.1),) * 2,
            purchase_price=(100, 400),
            step_minutes=1,
            min_voltage_pu=0.95,
            max_voltage_pu=1.05,
            pcc_max_mw=6,
            min_power_factor=0.95,
            storage_throughput_price=0,
            solver_seconds=5,
        )
        ports.append(IntervalNumericalPorts(local, inputs, name))

    cluster = ClusterSafetyDomain(
        policy=ClusterSafetyPolicy(),
        regions=tuple(regions),
        import_limit_mw=4,
        pf_target=0.95,
        context_id="pending",
    )
    return cluster, tuple(ports)


def test_opening_voltage_reserve_uses_nodal_forecast_and_preserves_stricter_bounds(cluster_model):
    cluster, _ = cluster_model
    region = cluster.regions[0]
    forecast = region.forecasts[0]
    lighter = forecast.model_copy(update={
        "load_p_mw": (forecast.load_p_mw[0], PowerInterval(low=1.0, high=1.0)),
    })
    region = region.model_copy(update={"forecasts": (forecast, lighter)})
    base = IntervalNetworkReserve(voltage_low_pu=(0.0, .001), pf_negative_mvar=1.2)
    updated = cluster_fleet.opening_reserve(region, region.initial, 0, 2, (0, 2), (0, .1), base)
    assert updated.voltage_high_pu[0] == 0 and updated.voltage_high_pu[1] > 0
    assert updated.voltage_low_pu == base.voltage_low_pu
    assert updated.pf_negative_mvar >= base.pf_negative_mvar
    assert cluster_fleet.opening_reserve(region, region.initial, 1, 1, (0, 2), (0, .1), base) == base


def test_startup_certifies_stationary_outputs_between_common_fractions(cluster_model):
    from oilfield_energy.workflows.cluster_execution.safety_controller import ClusterSafetyController

    domain, _ = cluster_model
    regions = []
    def point(value):
        return PowerInterval(low=value, high=value)

    # Two 0.2 MW generators at 30% leave about 0.06 MW of import.
    for region in domain.regions:
        network = region.network.model_copy(update={"pcc_min_mw": 0.05, "pcc_max_mw": 0.07})
        forecast = region.forecasts[0].model_copy(update={
            "load_p_mw": (point(0), point(0.18)), "load_q_mvar": (point(0), point(0)),
        })
        p = tuple(0.06 if r.kind in ("wind", "pv") else 0 for r in region.devices.resources)
        initial = region.initial.model_copy(update={"p_mw": p, "q_mvar": (0.0,) * len(p)})
        regions.append(region.model_copy(update={"network": network, "forecasts": (forecast,) * 4, "initial": initial}))
    controller = ClusterSafetyController(domain.model_copy(update={"regions": tuple(regions)}))
    assert all(command.p_mw == region.initial.p_mw for command, region in zip(controller.terminal, regions, strict=True))


@pytest.mark.parametrize("distributed", [False, True])
def test_joint_rolling_uses_completed_states_from_the_shared_device_model(cluster_model, distributed):
    cluster, ports = cluster_model
    regions = cluster.regions
    feedback = run_cluster_fleet_feedback(
        cluster,
        tuple(ports),
        solver_seconds=5,
        observe=lambda minute: tuple(region.forecasts[minute] for region in regions),
        solver=solve_distributed_cluster_intervals if distributed else None,
    )

    assert not feedback.safety.failure
    assert len(feedback.safety.steps) == 2
    assert [window.start_minute for window in feedback.windows] == [0, 1]
    assert all(not window.failure for window in feedback.windows)
    if distributed:
        assert all(
            plan.solver_stop_reason == "distributed_feasible"
            for window in feedback.windows for plan in window.regions
        )
    first_state = feedback.safety.steps[0].after[0]
    assert isinstance(first_state, MultiDeviceState)
    plans = feedback.windows[1].regions[0].storage_energy_by_id_mwh
    assert (
        plans
        and {key: row[0] for key, row in plans.items()}
        == first_state.storage_energy_mwh
    )
    assert all(step.path.pcc_p_mw.high < 4 for step in feedback.safety.steps)


def test_streamed_cluster_steps_replay_the_same_control_chain(cluster_model, tmp_path):
    cluster, ports = cluster_model
    controller = ClusterSafetyController(cluster)

    def observe(minute: int):
        return tuple(region.forecasts[minute] for region in controller.domain.regions)

    retained = run_cluster_fleet_feedback(cluster, ports, solver_seconds=5, observe=observe)
    journal = tmp_path / "minutes.jsonl"
    with journal.open("x", encoding="utf-8") as target:
        def save(step: ClusterSafetyStep) -> None:
            assert len(controller.steps) == 1
            target.write(step.model_dump_json() + "\n")

        streamed = run_cluster_fleet_feedback(
            controller.domain, ports, solver_seconds=5, observe=observe,
            controller=controller, on_step=save, retain_steps=False,
        )
    assert not streamed.safety.failure
    assert streamed.safety == retained.safety.model_copy(update={"steps": ()})
    with journal.open(encoding="utf-8") as source:
        records = (ClusterSafetyStep.model_validate_json(line) for line in source)
        assert replay_cluster_safety(streamed.safety, recorded_steps=records) == 2
    assert replay_cluster_safety(retained.safety) == 2


def test_short_window_only_anchors_storage_with_a_declared_target(cluster_model):
    cluster, ports = cluster_model
    port = ports[0]
    fixed, free = port.inputs.storage
    port = replace(port, inputs=replace(port.inputs, storage=(replace(fixed, terminal_mwh=0.25), free)))
    state = cluster.regions[0].initial
    plan = port.propose(0, state).result
    targets = port.reference_targets(plan, 1)
    assert targets == {fixed.id: plan.storage_energy_by_id_mwh[fixed.id][1]}
    window = port.window(0, state, stop_period=1, terminal_mwh=targets)
    assert [device.terminal_mwh for device in window.storage] == [targets[fixed.id], None]
    with pytest.raises(ValueError, match="declared storage targets"):
        port.window(0, state, stop_period=1, terminal_mwh={**targets, free.id: 0.25})


@pytest.mark.parametrize("scope", ["second", None])
def test_pf_rejection_replans_all_members_and_recertifies_every_period(cluster_model, monkeypatch, scope):
    cluster, ports = cluster_model
    requests, checked_minutes = [], []
    events = []
    original = cluster_fleet.certify_cluster_joint_boxes

    def solve(request, **options):
        requests.append(request)
        assert options["feasibility_start"]
        return solve_cluster_intervals(request, **options)

    def certify(domain, boxes, minute):
        result = original(domain, boxes, minute)
        checked_minutes.append(minute)
        if len(requests) == 1 and minute == 1:
            p = PowerInterval(low=1, high=1)
            q_max = tan(acos(0.95)) + 1e-8
            q = PowerInterval(low=q_max, high=q_max)
            raise PowerFactorEnvelopeFailure("PF test witness", scope, minute, 0.95, p, q)
        return result

    monkeypatch.setattr(cluster_fleet, "solve_cluster_intervals", solve)
    monkeypatch.setattr(cluster_fleet, "certify_cluster_joint_boxes", certify)
    plans = cluster_fleet.coordinate_fleet_window(
        cluster, ports, tuple(region.initial for region in cluster.regions), 0, 5,
        trace=AlgorithmTrace(events.append),
    )
    assert [e["node"] for e in events if e["kind"] == "start"] == ["misocp", "scip", "ac_check"] * 2
    assert [e["outcome"] for e in events if e.get("node") == "ac_check" and e["kind"] == "finish"] == ["returned"] * 2
    assert [e["source"] for e in events if e.get("data") == "model_inputs"] == ["reference", "ac_check"]
    assert all(e["region"] is None and e["minute"] == 0 for e in events)
    assert checked_minutes == [0, 1, 0, 1]
    initial, retry = requests
    assert 0 < retry.solver_seconds < initial.solver_seconds
    assert retry.min_power_factor == initial.min_power_factor
    assert [key for key, _ in retry.regions] == [region.region for region in cluster.regions]
    for key, headroom in [(None, retry.pf_headroom_mvar),
                          *((key, r.pf_headroom_mvar) for key, r in retry.regions)]:
        assert headroom[0] == 0
        assert (headroom[1] > 0) == (key == scope)
    assert all(any(check.code == "PF_REPLAN" for check in plan.checks) for plan in plans)


def test_scoped_cluster_planning_keeps_metered_branch_constraints(cluster_model, monkeypatch):
    cluster, ports = cluster_model
    first, second = cluster.regions
    policy = cluster.policy.model_copy(update={"terminal_boundary": "study_end"})
    cluster = cluster.model_copy(update={
        "policy": policy,
        "regions": (first.model_copy(update={"required_receiving_branches": (0,)}), second),
    })
    requests = []

    def solve(request, **options):
        requests.append(request)
        return solve_cluster_intervals(request, **options)

    monkeypatch.setattr(cluster_fleet, "solve_cluster_intervals", solve)
    cluster_fleet.coordinate_fleet_window(cluster, ports, tuple(r.initial for r in cluster.regions), 0, 5)
    for request in requests:
        assert request.regions[0][1].branches[0].minimum_receiving_mw == 0
        assert request.regions[1][1].branches[0].minimum_receiving_mw is None


def test_single_interval_dispatch_at_the_original_pf_boundary(cluster_model):
    cluster, ports = cluster_model
    port = ports[1]
    inputs = replace(port.inputs, q_load_mvar=((0, 0.56),) * 2)
    plan = replace(port, inputs=inputs).propose(0, cluster.regions[1].initial).result
    assert len(plan.p_mw) == 2
    for p, q in zip(plan.p_mw, plan.q_mvar, strict=True):
        assert inputs.min_power_factor <= p / hypot(p, q) < inputs.min_power_factor + 1e-5
    assert plan.economic_cost_cny == pytest.approx(
        sum(p * price for p, price in zip(plan.p_mw, inputs.purchase_price, strict=True)) / 60
    )


@pytest.mark.parametrize("offset", [1, 2])
def test_single_window_curtails_for_an_interior_forecast_and_prices_nominal_import(cluster_model, offset):
    cluster, ports = cluster_model
    port = ports[1]
    normal = port.domain.forecasts[0]
    high_q = normal.loads[1].model_copy(update={"q_mvar": PowerInterval(low=0.1, high=0.57)})
    forecasts = [normal] * 6
    forecasts[3 + offset] = normal.model_copy(update={"loads": (normal.loads[0], high_q)})
    port = replace(port, domain=port.domain.model_copy(update={"forecasts": tuple(forecasts)}),
                   inputs=replace(port.inputs, step_minutes=3))
    plan, evidence = port.propose_with_network(3, cluster.regions[1].initial)
    assert plan.result.time_minutes == (3,)
    assert len(evidence) == 1 and len(evidence[0]) == 3 and all(c.certified for c in evidence[0])
    assert sum(row[0] for row in plan.result.resource_p_mw.values()) < 0.28
    assert plan.result.economic_cost_cny == pytest.approx(plan.result.p_mw[0] * 400 * 3 / 60)
    check = next(c for c in plan.result.checks if c.code == "FORECAST_AC")
    assert f"第 {3 + offset} 分钟" in check.reason and check.actual >= 0.95


def test_uncertifiable_forecast_identifies_minute_and_keeps_original_pf(cluster_model):
    cluster, ports = cluster_model
    port = ports[1]
    normal = port.domain.forecasts[0]
    high_q = normal.loads[1].model_copy(update={"q_mvar": PowerInterval(low=2, high=2)})
    failing = normal.model_copy(update={"loads": (normal.loads[0], high_q)})
    port = replace(port, domain=port.domain.model_copy(update={"forecasts": (normal, normal, normal, failing)}),
                   inputs=replace(port.inputs, step_minutes=2))
    with pytest.raises(ValueError, match=r"第 3 分钟.*要求 0.95.*未取得通过校核的计划"):
        port.propose(2, cluster.regions[1].initial)


def test_single_quality_retry_uses_ac_feedback_from_exhausted_tier(cluster_model, monkeypatch):
    cluster, ports = cluster_model
    port = replace(ports[1], quality_policy=ComputationQualityPolicy())
    original_realize = IntervalNumericalPorts.realize
    requests = []
    tightened = IntervalNetworkReserve(import_low_mw=0.1)

    def solve(request, **options):
        requests.append(request)
        return solve_intervals(request, **options)

    def realize(self, step, state, inputs, candidate, review, **options):
        if len(requests) == 1:
            raise ForecastReplan(["independent PCC rejection"], {(port.region, 1): tightened})
        return original_realize(self, step, state, inputs, candidate, review, **options)

    def verify_once(solve_and_check, _bases, seconds, **_options):
        # Model an attempt whose remaining time expires immediately after replay.
        try:
            return solve_and_check({}, seconds), ()
        except ForecastReplan as rejection:
            raise UncertifiedIntervalPlan(str(rejection), budget_exhausted=True) from rejection

    monkeypatch.setattr(single_interval, "solve_intervals", solve)
    monkeypatch.setattr(IntervalNumericalPorts, "realize", realize)
    monkeypatch.setattr(single_interval, "certified_interval_plan", verify_once)
    _, evidence = port.propose_with_network(0, cluster.regions[1].initial)
    initial, retry = requests
    assert retry.solver_seconds > initial.solver_seconds
    assert retry.network_reserve == (initial.network_reserve[0], tightened)
    assert retry.pcc_min_mw == initial.pcc_min_mw
    assert all(certificate.certified for period in evidence for certificate in period)
    port.propose(1, cluster.regions[1].initial)
    assert requests[-1].network_reserve == (initial.network_reserve[1],)


@pytest.mark.parametrize("constraint", ["thermal", "voltage"])
def test_redistribution_with_constant_total_load_replans_at_the_affected_bus(cluster_model, constraint):
    cluster, ports = cluster_model
    port = ports[1]
    normal = port.domain.forecasts[0]
    def forecast(pcc, end):
        return normal.model_copy(update={"loads": tuple(
            bus.model_copy(update={"p_mw": PowerInterval(low=p, high=p),
                                   "q_mvar": PowerInterval(low=0, high=0)})
            for bus, p in zip(normal.loads, (pcc, end), strict=True)
        )})
    net = port.domain.network
    rating = 0.3 if constraint == "thermal" else 10.0
    resistance = 0.0001 if constraint == "thermal" else 0.02
    voltage_limit = 1.05 if constraint == "thermal" else 1.0006
    net = net.model_copy(update={
        "branches": (net.branches[0].model_copy(update={"rating_mva": rating, "r_pu": resistance}),),
        "voltage_max_pu": voltage_limit,
    })
    port = replace(port, inputs=replace(
        port.inputs, step_minutes=2, max_voltage_pu=voltage_limit,
        branches=(replace(port.inputs.branches[0], s_max_mva=rating, r_pu=resistance),),
        p_load_mw=((1.55, 0.45),) * 2, q_load_mvar=((0, 0),) * 2,
    ), domain=port.domain.model_copy(update={
        "forecasts": (forecast(1.55, 0.45), forecast(2, 0)) * 2, "network": net,
    }))
    plan, evidence = port.propose_with_network(2, cluster.regions[1].initial)
    assert all(c.certified and c.branch_mva_upper[0] <= rating
               and c.voltage_bounds[1].high <= voltage_limit for c in evidence[0])
    assert 0.29 < sum(p[0] for p in plan.result.resource_p_mw.values()) < 0.301
    assert any(c.code == "FORECAST_REPLAN" for c in plan.result.checks)


def test_joint_plan_covers_simultaneous_midinterval_load_at_stricter_cluster_pf(cluster_model):
    cluster, ports = cluster_model
    regions = []
    planning_ports = []
    for region, port in zip(cluster.regions, ports, strict=True):
        normal = region.forecasts[0]
        peak = normal.model_copy(update={"load_q_mvar": (normal.load_q_mvar[0], PowerInterval(low=0.1, high=0.37))})
        regions.append(region.model_copy(update={"forecasts": (normal, normal, normal, peak)}))
        planning_ports.append(replace(port, inputs=replace(port.inputs, step_minutes=2),
                                      domain=port.domain.model_copy(update={"forecasts": port.domain.forecasts * 2})))
    cluster = cluster.model_copy(update={"regions": tuple(regions), "pf_target": 0.98})
    plans = cluster_fleet.coordinate_fleet_window(cluster, tuple(planning_ports), tuple(r.initial for r in regions), 2, 5)
    assert sum(p.p_mw[0] for p in plans) > 3.64
    for plan in plans:
        checks = {c.code: c for c in plan.checks}
        assert checks["FORECAST_AC"].actual >= 0.95
        assert checks["JOINT_FORECAST_AC"].actual >= 0.98
        assert "第 3 分钟" in checks["JOINT_FORECAST_AC"].reason


@pytest.mark.parametrize("staggered_peak", [False, True])
def test_cluster_forecast_hull_preserves_synchronized_minute_fallback(cluster_model, monkeypatch, staggered_peak):
    cluster, ports = cluster_model
    regions = []
    planning_ports = []
    for index, (region, port) in enumerate(zip(cluster.regions, ports, strict=True)):
        normal = region.forecasts[0]
        peak = normal.model_copy(update={
            "load_p_mw": (PowerInterval(low=1, high=1), normal.load_p_mw[1]),
        })
        window = tuple(peak if staggered_peak and minute == index else normal for minute in range(3))
        regions.append(region.model_copy(update={"forecasts": (*window, normal, normal, normal)}))
        planning_ports.append(replace(
            port, inputs=replace(port.inputs, step_minutes=3),
            domain=port.domain.model_copy(update={"forecasts": port.domain.forecasts * 3}),
        ))
    domain = cluster.model_copy(update={"regions": tuple(regions), "import_limit_mw": 4.05})
    exact_calls = []
    exact = cluster_fleet.certify_cluster_joint_boxes

    def certify_per_minute(domain, boxes, minute):
        exact_calls.append(minute)
        return exact(domain, boxes, minute)

    monkeypatch.setattr(cluster_fleet, "certify_cluster_joint_boxes", certify_per_minute)
    plans = cluster_fleet.coordinate_fleet_window(
        domain, tuple(planning_ports), tuple(r.initial for r in regions), 0, 5, stop_period=1,
    )
    assert exact_calls == ([0, 1, 2] if staggered_peak else [])
    for plan in plans:
        check = next(c for c in plan.checks if c.code == "JOINT_FORECAST_AC")
        assert check.actual >= domain.pf_target
        assert "共 3 分钟通过" in check.reason
        assert ("整个覆盖时段" in check.reason) != staggered_peak


def test_cluster_reserve_combines_changes_only_at_the_same_minute():
    from oilfield_energy.modules.dispatch.api import forecast_pcc_reserve
    from oilfield_energy.modules.dispatch.contracts import IntervalNetworkReserve, LoadDeviation

    up = LoadDeviation(0.5, 0.5, 0.1, 0.1)
    down = LoadDeviation(-0.5, -0.5, -0.1, -0.1)
    assert forecast_pcc_reserve(((up, down), (down, up)), 0.95) == IntervalNetworkReserve()
