"""Independent endpoint and dispatch totals on a two-member, lossless cluster."""

from dataclasses import replace
from datetime import datetime

import pytest

from oilfield_energy.bootstrap.adapters import cluster_fleet, cluster_fleet_inputs
from oilfield_energy.workflows.simulation.result_cluster_fleet import _tracking_check
from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import ClusterFleetProfile
from oilfield_energy.bootstrap.adapters.inventory_fleet import (
    InventoryBaseline,
    prepare_inventory_baseline,
)
from oilfield_energy.bootstrap.adapters.single_fleet_input import FleetProfile
from oilfield_energy.modules.dispatch.contracts import IntervalNoSolution
from oilfield_energy.modules.power_flow.api import DailyPowerFactorLine
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.studies.contracts import RenewableExecutionEvent
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.workflows.cluster_execution.api import replay_cluster_safety
from oilfield_energy.workflows.research_case.contracts_fleet import FleetClusterLimits, FleetNetworkObjective
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkInventory
from tests.support.network_inventory import catalog


def scenario(
    *, pv_trip: bool, event_interval: tuple[int, int] = (60, 180), metered_feeder: bool = False,
) -> ClusterFleetProfile:
    source = catalog()
    profiles = []
    for region in source["regions"]:
        region["resources"] = region["resources"][:1] if pv_trip else []
        if region["resources"]:
            region["resources"][0]["capacity"] = 1000
        if metered_feeder:
            region["nodes"].append({
                "id": "grid", "station": "outside", "name": "grid", "voltage_kv": 10,
                "external": True,
            })
            region["branches"].append({
                "name": "feeder", "start": "grid", "end": "bus", "source": "synthetic",
                "rating_mva": 10,
            })
    baseline = InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00"))
    for region in NetworkInventory.model_validate(source).regions:
        nodes, study = prepare_inventory_baseline(region, baseline)
        demand = (1.0,) * 4 if pv_trip else (1.0, 2.0, 1.0, 1.0)
        if metered_feeder:
            meter = DailyPowerFactorLine(
                branch_id=f"{region.id}-branch-1", label="feeder", station_bus="bus",
            )
            study = study.model_copy(update={"daily_power_factor_lines": (meter,)})
        study = study.model_copy(
            update={
                "p_load_mw": tuple((p, 0.0) if metered_feeder else (p,) for p in demand),
                "q_load_mvar": ((0.0, 0.0) if metered_feeder else (0.0,),) * 4,
            }
        )
        events = ()
        if study.pv:
            events = (
                RenewableExecutionEvent(
                    event_id="trip",
                    event_type="pv_drop",
                    target=region.id,
                    device_id=study.pv[0].id,
                    start_second=event_interval[0],
                    end_second=event_interval[1],
                    magnitude=0.0,
                ),
            )
        profiles.append(
            (
                region.id.upper(),
                FleetProfile(study, nodes, "0" * 64, execution_events=events),
            )
        )
    return ClusterFleetProfile(tuple(profiles), 10, 0.95, None, "0" * 64)


@pytest.mark.parametrize("pv_trip", [False, True])
def test_safe_trajectory_records_actual_tracking_error(pv_trip):
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination",
        region="A",
        steps=4,
        sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    )
    result = run_simulation(request, input_case=scenario(pv_trip=pv_trip))
    execution = result.cluster_execution
    assert not result.executive_summary.overall_passed
    assert not execution.safety.failure
    assert replay_cluster_safety(execution.safety) == 60
    check = next(
        c for c in result.validation_items if c.code == "P_TRACKING" and c.scope == "A"
    )
    assert check.assessment_status == "violated"
    assert check.actual == pytest.approx(0.25 if pv_trip else 1.0)
    assert check.limit == pytest.approx(0.05)
    assert any(step.forecast_excursion for step in execution.safety.steps) is pv_trip


def test_subminute_event_is_recorded_even_when_both_boundary_observations_are_nominal():
    profile = scenario(pv_trip=True, event_interval=(20, 40))
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination",
        region="A",
        steps=4,
        sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    )
    safety = run_simulation(request, input_case=profile).cluster_execution.safety
    assert safety.steps[0].forecast_excursion
    assert safety.steps[0].external_continuation == "certified"
    assert replay_cluster_safety(safety) == 60


def test_joint_network_objective_continues_with_short_windows_when_reference_times_out(monkeypatch):
    original = cluster_fleet.solve_cluster_intervals
    lengths = []

    def solve(inputs, **kwargs):
        periods = len(inputs.regions[0][1].purchase_price)
        lengths.append(periods)
        assert kwargs["feasibility_start"] is (periods == 4)
        assert inputs.objective.mode == "loss"
        assert inputs.objective.voltage_budget_pu2 == 0.015
        if periods > 1:
            raise IntervalNoSolution("timelimit")
        return original(inputs, **kwargs)

    monkeypatch.setattr(cluster_fleet, "solve_cluster_intervals", solve)
    profile = replace(scenario(pv_trip=False), network_objective=FleetNetworkObjective(
        voltage_budget_pu2=0.015, source="test",
    ))
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination", region="A", steps=4, sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    )
    result = run_simulation(request, input_case=profile)
    objectives = result.cluster_objectives
    assert set(lengths) == {1, 4}
    assert objectives.reference is None
    assert objectives.accepted_windows == 3
    assert objectives.metered_minutes == 60
    assert objectives.sampled.active_loss_mwh == pytest.approx(0)
    assert objectives.sampled.import_and_storage_cost_cny > 0
    assert not result.executive_summary.overall_passed


def test_frozen_loss_recovery_horizon_reaches_finite_execution():
    previous = FleetNetworkObjective(voltage_budget_pu2=0.015, source="test")
    assert "loss_recovery_minutes" not in previous.model_dump()
    limits = FleetClusterLimits.model_validate({
        "import_limit_mw": 10,
        "min_power_factor": 0.95,
        "source": "test",
        "backup_mode": "finite_study",
        "network_objective": {**previous.model_dump(), "loss_recovery_minutes": 4},
    })
    profile = replace(
        scenario(pv_trip=False),
        backup_mode=limits.backup_mode,
        network_objective=limits.network_objective,
    )
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination", region="A", steps=4, sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    )

    result = run_simulation(request, input_case=profile)

    safety = result.cluster_execution.safety
    assert safety.domain.policy.loss_recovery_minutes == 4
    assert safety.initial_continuation.context_id == safety.domain.context_id
    assert not safety.failure
    assert replay_cluster_safety(safety) == 60


@pytest.mark.parametrize("timeout", [False, True])
def test_regional_offers_in_finite_service_keep_the_certified_backup(monkeypatch, timeout):
    default = FleetNetworkObjective(voltage_budget_pu2=0.015, source="test")
    assert "coordination" not in default.model_dump()
    objective = FleetNetworkObjective.model_validate({
        **default.model_dump(), "coordination": "regional_offers",
    })
    profile = replace(
        scenario(pv_trip=False, metered_feeder=True), backup_mode="finite_study", network_objective=objective,
    )
    request = ResearchSimulationRequest.model_validate({
        "scenario_type": "cluster_coordination", "region": "A", "steps": 4, "sample_step_seconds": 10,
        "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
    })
    original = cluster_fleet_inputs.solve_distributed_cluster_intervals
    calls = []

    def coordinate(inputs, **kwargs):
        calls.append(tuple(name for name, _ in inputs.regions))
        if timeout:
            raise IntervalNoSolution("timelimit")
        solution = original(inputs, **kwargs)
        assert solution.status == "distributed_feasible"
        return solution

    monkeypatch.setattr(cluster_fleet_inputs, "solve_distributed_cluster_intervals", coordinate)
    result = run_simulation(request, input_case=profile)
    execution = result.cluster_execution
    assert result.solver["method"] == "regional_offers"
    assert result.solver["optimality_scope"] == "global_optimality_unproven"
    assert next(row for row in result.validation_items if row.code == "JOINT_FORECAST_AC").validation_basis == "day_ahead"
    assert len(calls) >= 4 and set(calls) == {("A", "B")}
    assert "HiGHS" in execution.policy.source
    assert len(execution.rolling_updates) == 4
    assert all(bool(window.p_target_mw) == (not timeout) for window in execution.rolling_updates)
    if timeout:
        assert all(not window.adopted for window in execution.rolling_updates)
    assert not execution.safety.failure
    assert replay_cluster_safety(execution.safety) == 60


def test_finite_service_certifies_the_declared_feeder_in_each_region():
    profile = replace(scenario(pv_trip=False, metered_feeder=True), backup_mode="finite_study")
    request = ResearchSimulationRequest.model_validate({
        "scenario_type": "cluster_coordination", "region": "A", "steps": 4, "sample_step_seconds": 10,
        "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
    })

    execution = run_simulation(request, input_case=profile).cluster_execution
    assert execution is not None
    safety = execution.safety

    assert safety is not None
    assert not safety.failure
    assert safety.initial_continuation is not None
    assert [r.required_receiving_branches for r in safety.domain.regions] == [(0,), (0,)]
    assert all(
        set(step.receiving_lower_mw_by_region) == {"A", "B"}
        for step in safety.initial_continuation.steps
    )
    assert all(
        (trace.feeder_receiving_lower_mw or {}).get(0, -1) > 0
        for step in safety.steps for trace in step.simulation
    )
    assert replay_cluster_safety(safety) == 60


def test_direct_run_rejects_an_event_that_would_disappear_between_samples():
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination",
        region="A",
        steps=4,
        sample_step_seconds=10,
    )
    with pytest.raises(ValueError, match="采样网格"):
        run_simulation(
            request, input_case=scenario(pv_trip=True, event_interval=(21, 24))
        )


def test_budget_exhaustion_retains_every_attempt_and_does_not_claim_an_ac_check(
    monkeypatch,
):
    def exhausted(*args, **kwargs):
        raise IntervalNoSolution("timelimit")

    monkeypatch.setattr(cluster_fleet, "solve_cluster_intervals", exhausted)
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination",
        region="A",
        steps=4,
        sample_step_seconds=10,
        solver={"quality_policy": "quality-first-v1"},
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    )
    result = run_simulation(request, input_case=scenario(pv_trip=False))
    quality = result.computation_quality.reference_optimizations["optimized"][0]
    assert quality.status == "budget_exhausted"
    assert (
        tuple(a.budget_seconds for a in quality.attempts)
        == result.computation_quality.policy.solve_seconds
    )
    assert all(
        not a.feasible and a.solver_status == "timelimit" for a in quality.attempts
    )
    assert all(
        w.optimization_quality["cluster"] == (quality,)
        for w in result.cluster_execution.rolling_updates
    )
    check = next(c for c in result.validation_items if c.code == "JOINT_FORECAST_AC")
    assert check.assessment_status == "not_computed"
    assert len(result.cluster_execution.safety.steps) == 60


def test_feasible_window_with_unproven_quality_remains_viewable(monkeypatch):
    original = cluster_fleet.solve_cluster_intervals

    def feasible_without_gap(*args, **kwargs):
        solution = original(*args, **kwargs)
        return replace(
            solution,
            regions={
                name: replace(region, status="userinterrupt", relative_gap=None)
                for name, region in solution.regions.items()
            },
        )

    monkeypatch.setattr(cluster_fleet, "solve_cluster_intervals", feasible_without_gap)
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination",
        region="A",
        steps=4,
        sample_step_seconds=10,
        solver={"quality_policy": "quality-first-v1"},
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    )
    result = run_simulation(request, input_case=scenario(pv_trip=False))
    assert (
        result.computation_quality.reference_optimizations["optimized"][0].status
        == "stopped"
    )
    intraday = next(
        stage for stage in result.cluster_execution.stages if stage.stage == "intraday"
    )
    assert intraday.status == "unknown"
    assert len(result.cluster_execution.safety.steps) == 60


def test_regional_offer_with_explicit_storage_checkpoint_has_no_global_gap():
    pack = catalog()
    pack["members"].append("c")
    pack["regions"].append({**pack["regions"][1], "id": "c", "title": "c"})
    pcs = next(row for row in pack["regions"][0]["resources"] if row["kind"] == "storage")
    pack["regions"][0]["resources"] = [{**pcs, "capacity": 0.1}]
    baseline = InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00"))
    profiles = []
    for region in NetworkInventory.model_validate(pack).regions:
        nodes, study = prepare_inventory_baseline(region, baseline)
        study = study.model_copy(update={
            "storage": tuple(device.model_copy(update={"terminal_mwh": 1.0}) for device in study.storage),
            "purchase_price": (100.0,) * 4,
            "terminal_energy_tolerance_mwh": 0.005,
            "p_load_mw": ((1.0,),) * 4, "q_load_mvar": ((0.0,),) * 4,
        })
        profile = FleetProfile(study, nodes, "0" * 64)
        profiles.append((region.id.upper(), replace(profile, storage_energy_events=profile.energy_events())))
    objective = FleetNetworkObjective(method="economic_reference_v1", coordination="regional_offers", source="test")
    scope = ClusterFleetProfile(
        tuple(profiles), 10, 0.95, None, "0" * 64, backup_mode="finite_study", network_objective=objective,
    )
    request = ResearchSimulationRequest.model_validate({
        "scenario_type": "cluster_coordination", "region": "A", "steps": 4, "sample_step_seconds": 10,
        "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
    })
    execution = run_simulation(request, input_case=scope).cluster_execution
    assert execution.rolling_updates[0].p_target_mw, execution.rolling_updates[0].reason
    plans = next(stage.regions for stage in execution.stages if stage.stage == "day_ahead")
    assert len(plans) == 3
    assert all(row.solver_stop_reason == "distributed_feasible" and row.solver_relative_gap is None for row in plans)
    assert len(execution.safety.domain.energy_targets) == 1
    assert replay_cluster_safety(execution.safety) == 60


@pytest.mark.parametrize("price", [0.0, 500.0])
def test_cluster_honors_the_declared_terminal_storage_band(price):
    pack = catalog()
    device = next(
        item for item in pack["regions"][0]["resources"] if item["kind"] == "storage"
    )
    device["capacity"] = 0.01
    pack["regions"][0]["resources"] = [device]
    baseline = InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00"))
    profiles = []
    for region in NetworkInventory.model_validate(pack).regions:
        nodes, study = prepare_inventory_baseline(region, baseline)
        study = study.model_copy(
            update={
                "storage": tuple(
                    pcs.model_copy(update={"terminal_mwh": 1.02})
                    for pcs in study.storage
                ),
                "purchase_price": (price,) * 4,
                "terminal_energy_tolerance_mwh": 0.03,
                "p_load_mw": ((1.0,),) * 4,
                "q_load_mvar": ((0.0,),) * 4,
            }
        )
        profiles.append((region.id.upper(), FleetProfile(study, nodes, "0" * 64)))
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination",
        region="A",
        steps=4,
        sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    )
    result = run_simulation(
        request,
        input_case=ClusterFleetProfile(tuple(profiles), 10, 0.95, None, "0" * 64),
    )
    check = next(
        c
        for c in result.validation_items
        if c.code == f"STORAGE_TERMINAL_ENERGY:{device['id']}"
    )
    assert check.assessment_status == "passed"
    assert 0.0 < check.actual <= check.limit == pytest.approx(0.03)
    assert replay_cluster_safety(result.cluster_execution.safety) == 60
    if price:
        assert "期末储能" in result.cluster_execution.safety.steps[-1].reason


@pytest.mark.parametrize(
    ("low", "high", "complete", "status"),
    [
        (0.97, 1.03, True, "passed"),
        (0.97, 1.03, False, "unknown"),
        (1.02, 1.06, True, "unknown"),
        (0.90, 0.94, False, "violated"),
    ],
)
def test_tracking_compares_the_whole_certified_interval(low, high, complete, status):
    samples = [(1, PowerInterval(low=low, high=high), 1.0)]
    check = _tracking_check("P", samples, complete, 0.05, 1e-8, "MW")
    assert check.status == status
