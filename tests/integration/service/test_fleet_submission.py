"""Public single-grid job boundary for empty and co-located device fleets."""

from dataclasses import replace
import json
from time import monotonic, sleep

import pytest

from oilfield_energy.modules.dispatch.contracts import JOINT_PQ_MODEL, PURCHASE_ENERGY_TOLERANCE_MWH
from oilfield_energy.modules.studies.contracts import RenewableExecutionEvent
from oilfield_energy.workflows.single_execution.api import optimized_execution_bill, verify_unified_execution
from oilfield_energy.bootstrap.adapters.single_fleet_execution import preview_fleet
from oilfield_energy.bootstrap.adapters.single_fleet_input import FleetProfile
from oilfield_energy.workflows.research_case.contracts import LocalOperatingRules, SingleFleetProfile
from oilfield_energy.workflows.research_case.contracts_inventory import InventoryRegion
from oilfield_energy.service import ResearchSimulationRequest, SimulationResult, run_simulation
from oilfield_energy.web_api import create_app
from tests.support.http_client import running_client
from tests.support.network_inventory import catalog


def planning_trace(client, job_url):
    path = job_url + "/algorithm-trace"
    page = client.get(path).json()
    events = list(page["events"])
    while page["more"]:
        page = client.get(f"{path}?after={page['cursor']}&stream={page['stream']}").json()
        events.extend(page["events"])
    nodes = {"misocp", "scip", "ac_check"}
    starts = [e for e in events if e["kind"] == "start" and e["node"] in nodes]
    finishes = [e for e in events if e["kind"] == "finish" and e["node"] in nodes]
    assert [(e["operation_id"], e["node"]) for e in starts] == [(e["operation_id"], e["node"]) for e in finishes]
    return starts, [e for e in events if e["kind"] == "transfer" and e["data"] == "model_inputs"]


def fleet_source(equipment):
    inventory = catalog()
    region = inventory["regions"][0]
    inventory.update(members=[region["id"]], regions=[region], ties=[])
    nodes = [
        {"id": key, "station": key, "name": key, "voltage_kv": 10}
        for key in ("pcc", "load")
    ]
    region.update(
        nodes=nodes,
        branches=[
            {
                "name": "line",
                "start": "pcc",
                "end": "load",
                "source": "fixture",
                "rating_mva": 10,
            }
        ],
        resources=[
            {
                "id": f"{kind}_{i}",
                "name": f"{kind} {i}",
                "node": "load",
                "kind": kind,
                "capacity": {"wind": 0.5, "pv": 500, "svg": 0.2}[kind],
                "energy_mwh": None,
                "source": "fixture",
            }
            for i, kind in enumerate(equipment)
        ],
        impedances=[],
    )
    source = {
        "version": "research-network-v1",
        "title": "Fleet fixture",
        "network": inventory,
        "member_cases": [],
        "fleet_profile": {
            "start": "2025-09-01T08:00:00+08:00",
            "network": {
                "network_id": "fleet",
                "pcc_bus_id": "pcc",
                "base_mva": 10,
                "buses": [
                    {"bus_id": n["id"], "name": n["name"], "nominal_voltage_kv": 10}
                    for n in nodes
                ],
                "branches": [
                    {
                        "branch_id": "line",
                        "from_bus_id": "pcc",
                        "to_bus_id": "load",
                        "kind": "line",
                        "r_pu": 0.0001,
                        "x_pu": 0.0002,
                        "s_max_mva": 10,
                    }
                ],
                "operating_modes": [{"mode_id": "normal", "description": "Fixture"}],
                "default_operating_mode_id": "normal",
                "provenance": {
                    "source": "fixture",
                    "dataset_version": "fixture",
                    "synthetic": True,
                },
            },
            **{
                kind: [
                    {"id": f"{kind}_{i}", "bus": "load", "available_mw": [0.2]}
                    for i, k in enumerate(equipment)
                    if k == kind
                ]
                for kind in ("wind", "pv")
            },
            "svg": [
                {
                    "id": f"svg_{i}",
                    "bus": "load",
                    "s_mva": 0.2,
                    "low_mvar": -0.2,
                    "high_mvar": 0.2,
                    "startup_mvar": 0.07,
                }
                for i, k in enumerate(equipment)
                if k == "svg"
            ],
            "p_load_mw": [[0, 2]],
            "q_load_mvar": [[0, 0.3]],
            "purchase_price": [400],
            "pcc_max_mw": 5,
            "min_power_factor": 0.9,
            "min_voltage_pu": 0.95,
            "max_voltage_pu": 1.05,
            "storage_throughput_cny_per_mwh": 25,
        },
    }
    return source


@pytest.mark.parametrize(("axis", "value"), [("buses", {}), ("branches", "not an array")])
def test_frozen_fleet_rejects_malformed_network_axes(axis, value):
    profile = fleet_source(())["fleet_profile"]
    profile["network"][axis] = value
    with pytest.raises(ValueError, match="fleet network buses and branches must be arrays"):
        SingleFleetProfile.model_validate(profile)


@pytest.mark.parametrize(
    "equipment", [(), ("pv", "pv"), ("wind", "wind", "pv", "pv", "svg", "svg")]
)
def test_saved_fleet_uses_normal_submission(tmp_path, equipment):
    source = fleet_source(equipment)
    budgets = (20.5, 60, 120) if equipment else None
    if not equipment:
        source["fleet_profile"]["purchase_price"] = [0]
    case_id = "a" * 32
    path = "/api/research/cases/" + case_id
    with running_client(create_app(root=tmp_path)) as client:
        saved = client.post(path, source)
        assert saved.status_code == 200, saved.body
        selected = next(
            row
            for row in client.get("/api/research/cases?cluster=false").json()["cases"]
            if row["case_id"] == case_id
        )
        assert selected["intervals"] == 1
        options = {
            "experiment": {},
            "expected_revision": selected["input_sha256"],
            "request": {
                "name": selected["title"],
                "region": selected["regions"][0],
                "steps": 1,
                "sample_step_seconds": 10,
                "storage_enabled": bool(equipment),
                "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
                **({"solver": {"single_solve_seconds": budgets}} if budgets else {}),
            },
        }
        assert (
            client.post(
                path + "/runs", {**options, "expected_revision": "0" * 64}
            ).status_code
            == 422
        )
        queued = client.post(path + "/runs", options)
        assert queued.status_code == 202, queued.body
        job = queued.json()
        assert job.get("result_kind") is None
        status_url = "/api/simulations/" + job["simulation_id"]
        deadline = monotonic() + 60
        while job["state"] in {"queued", "running"}:
            assert monotonic() < deadline, job
            sleep(0.1)
            job = client.get(status_url).json()

        assert job["state"] == "succeeded", job
        result_url = status_url + "/result"
        revision = selected["input_sha256"]
        response = client.get(f"{result_url}?case_id={case_id}&case_revision={revision}")
        assert response.status_code == 200, response.body[:600]
        result = SimulationResult.model_validate_json(response.body)
        frozen = client.get(f"/api/research/runs/{job['simulation_id']}/input").json()
        assert frozen["request"]["solver"].get("single_solve_seconds") == (list(budgets) if budgets else None)
        assert result.request.solver.single_solve_seconds == budgets
        expected_budgets = budgets or (180, 600, 1800)
        assert result.computation_quality.policy.solve_seconds == expected_budgets
        reference, = result.computation_quality.reference_optimizations["optimized"]
        assert reference.attempts[0].budget_seconds == expected_budgets[0]
        assert result.metadata.dataset_sha256 == frozen["profile_sha256"] != revision
        assert response.json()["metadata"]["research_run"] == {
            "simulation_id": job["simulation_id"], "case_id": case_id, "case_revision": revision,
        }
        if not equipment:
            assert client.get(f"{result_url}?case_id={'b' * 32}&case_revision={revision}").status_code == 409
            assert client.get(f"{result_url}?case_id={case_id}&case_revision={frozen['profile_sha256']}").status_code == 409
            assert client.get(f"{result_url}?case_id={case_id}").status_code == 422
            path_to_result = tmp_path / job["simulation_id"] / "result.json"
            legacy = response.json()
            del legacy["metadata"]["research_run"]
            path_to_result.write_text(json.dumps(legacy), encoding="utf-8")
            assert client.get(result_url).status_code == 200
            legacy["request"]["storage_enabled"] = not legacy["request"]["storage_enabled"]
            path_to_result.write_text(json.dumps(legacy), encoding="utf-8")
            assert client.get(result_url).status_code == 409
            wrong_task = response.json()
            wrong_task["metadata"]["research_run"]["simulation_id"] = "b" * 32
            path_to_result.write_text(json.dumps(wrong_task), encoding="utf-8")
            mismatch = client.get(result_url)
            assert mismatch.status_code == 409 and "冻结输入" in mismatch.json()["detail"]
            path_to_result.write_bytes(response.body)
        assert "economic_improvement_percent" not in response.json()["executive_summary"]
        assert all(item.code != "SINGLE_ECONOMIC_REQUIREMENT" for item in result.validation_items)
        assert "baseline" not in result.solver
        if not equipment:
            assert result.executive_summary.reference_plan_cost_cny == 0
        starts, inputs = planning_trace(client, status_url)
        assert [e["source"] for e in inputs] == ["reference"]
        assert [e["node"] for e in starts] == ["misocp", "scip", "ac_check"]
        assert all(e["minute"] == 0 and e["region"] == source["network"]["regions"][0]["id"] for e in starts)
        execution = result.single_execution
        assert result.solver["planning_model_version"] == JOINT_PQ_MODEL
        item = next(c for c in result.validation_items if c.code == "AC_NETWORK")
        assert item.passed and item.actual >= item.limit and "15 分钟" in item.explanation
        [check] = [c for c in result.solver["optimized"]["forecast_checks"] if c["code"] == "FORECAST_AC"]
        assert check["actual"] == pytest.approx(item.actual)
        assert (
            execution.policy.second_inputs.load_fraction
            == execution.policy.second_inputs.renewable_fraction
            == 0
        )
        assert execution.completed_minutes == 15
        assert (
            tuple(r.kind for r in execution.unified.domain.devices.resources)
            == equipment
        )
        assert {r.bus for r in execution.unified.domain.devices.resources} <= {"load"}
        assert execution.last_completed_state.storage_energy_by_id_mwh == {}
        assert execution.unified.status == "passed"
        assert all(step.simulation.external is None for step in execution.unified.steps)
        (proposal,) = execution.unified.economic_proposals
        assert proposal.pq_witness.inputs.version == JOINT_PQ_MODEL
        assert proposal.result.storage_energy_by_id_mwh == {}


@pytest.mark.parametrize("region", ["shaji", "xinzhai"])
def test_yanan_fleet_uses_the_same_purchase_strategy_after_region_rename(tmp_path, region):
    source = fleet_source(("pv",))
    source["network"]["regions"][0]["id"] = region
    source["network"]["members"] = [region]
    path = "/api/research/cases/" + "c" * 32
    with running_client(create_app(root=tmp_path)) as client:
        saved = client.post(path, source)
        assert saved.status_code == 200, saved.body
        queued = client.post(path + "/runs", {
            "request": {
                "region": region.upper(), "steps": 1,
                "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
            },
        })
        assert queued.status_code == 202, queued.body
        job = queued.json()
        job_id = job["simulation_id"]
        url = f"/api/simulations/{job_id}"
        deadline = monotonic() + 60
        while job["state"] in {"queued", "running"}:
            assert monotonic() < deadline, job
            sleep(0.1)
            job = client.get(url).json()
        assert job["state"] == "succeeded", job
        frozen = client.get(f"/api/research/runs/{job_id}/input").json()
        assert frozen["request"]["solver"]["single_objective"] == "purchased_energy"
        result = SimulationResult.model_validate(client.get(url + "/result").json())
        assert result.execution_bill.metered_minutes == 15
        snapshot = json.loads(result.single_execution.input_record.input_snapshot_json)
        assert snapshot["primal_start"]["reference_objective"] == "feasibility"
        assert snapshot["primal_start"]["rolling_objective"] == "feasibility"
        reference, = result.computation_quality.reference_optimizations["optimized"]
        selected = reference.attempts[reference.selected_attempt - 1]
        assert selected.objective_mwh is not None and selected.forecast_purchased_mwh is not None
        assert selected.secondary_status in {"accepted", "rejected"}
        assert selected.model_lower_bound_cny is None
        unified = result.single_execution.unified
        study = snapshot["study"]
        assert unified.domain.economic_prices_cny_per_mwh == (study["purchase_price"][0],) * 15
        assert unified.domain.economic_rates is not None
        assert unified.domain.economic_rates.storage_throughput_cny_per_mwh == study[
            "storage_throughput_cny_per_mwh"
        ]
        (admission,) = unified.target_admissions
        assert admission.selection_rule == "purchased_energy_then_cost"
        assert admission.selected_candidate is not None
        adopted_purchase = admission.candidate_purchased_mwh[admission.selected_candidate]
        assert adopted_purchase is not None
        measured_candidates = tuple(value for value in admission.candidate_purchased_mwh if value is not None)
        assert adopted_purchase <= min(measured_candidates) + PURCHASE_ENERGY_TOLERANCE_MWH


def startup_profile(name, p, q, **readings):
    data = fleet_source(("wind",))
    region = InventoryRegion.model_validate({**data["network"]["regions"][0], "id": name})
    study = data["fleet_profile"]
    study.update(p_load_mw=[[0, p]], q_load_mvar=[[0, q]], min_power_factor=0.9)
    study["wind"][0].update(available_mw=[0.5], apparent_mva=0.8, reactive_limit_mvar=0.4, **readings)
    for axis in ("p_load_mw", "q_load_mvar", "purchase_price"):
        study[axis] *= 4
    study["wind"][0]["available_mw"] *= 4
    return FleetProfile(SingleFleetProfile.model_validate(study), region, "a" * 64)


def cluster_source(profiles, import_limit, minimum_pf):
    case = fleet_source(("wind",))
    case.pop("fleet_profile")
    case["network"].update(members=[r.region.id for r in profiles],
                           regions=[r.region.model_dump(mode="json") for r in profiles])
    case.update(region_profiles={r.region.id: r.study.model_dump(mode="json") for r in profiles},
                cluster_limits={"import_limit_mw": import_limit, "min_power_factor": minimum_pf, "source": "fixture"})
    return case


def test_local_reverse_sample_survives_positive_minute_average():
    profile = startup_profile("A", 0.4, 0)
    wind = profile.study.wind[0].model_copy(update={"available_mw": (0.25,) * 4})
    study = profile.study.model_copy(update={"wind": (wind,), "local_rules": LocalOperatingRules()})
    event = RenewableExecutionEvent(
        event_type="wind_surge", event_id="surge", target="A", device_id="wind_0",
        start_second=20, end_second=30, magnitude=2,
    )
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=4, sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=replace(profile, study=study, execution_events=(event,)))
    assert result.local_operation.regions["A"][0].pcc_mw > 0
    reverse = next(check for check in result.execution_network.checks if check.kind == "reverse_flow")
    assert reverse.assessed_minutes == 60 and reverse.violation_minutes == 1
    assert (reverse.first.minute, reverse.first.sample_second, reverse.first.component) == (0, 20, "pcc")
    assert reverse.first.value < 0 and reverse.first.limit == 0
    assert result.execution_network.stop is None
    assert result.executive_summary.headline == "现行运行已完成，存在越限"


@pytest.mark.parametrize("end_second,completed", [(40, 60), (80, 1)])
def test_wind_excursion_recertifies_only_from_an_admissible_boundary(end_second, completed):
    profile = startup_profile("A", 2, 0.1)
    event = RenewableExecutionEvent(event_type="wind_drop", event_id="drop", target=profile.region.id,
                                    device_id="wind_0", start_second=20, end_second=end_second, magnitude=0)
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=4, sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=replace(profile, execution_events=(event,)))
    proof = result.single_execution.unified
    row = proof.steps[0]
    assert len(proof.steps) == completed, proof.reason
    bill = result.execution_bill
    assert bill.completed_minutes == bill.metered_minutes == completed and bill.requested_minutes == 60
    safety = result.execution_network
    assert safety.completed_minutes == completed and safety.missing_point_minutes == 0
    assert all(check.assessed_minutes == completed and not check.violation_minutes for check in safety.checks)
    assert bill.metered_charges.purchase_cost_cny > 0
    assert bill.full_period_cost_cny == (bill.metered_charges.total_cny if completed == 60 else None)
    assert bill.full_period_purchased_mwh == (bill.metered_charges.purchased_mwh if completed == 60 else None)
    legacy = bill.model_dump(exclude={"full_period_purchased_mwh"})
    assert type(bill).model_validate(legacy) == bill
    with pytest.raises(ValueError, match="full-period PCC import"):
        type(bill).model_validate({**legacy, "full_period_purchased_mwh": 0})
    assert result.executive_summary.reference_plan_cost_cny is not None
    assert "optimized_economic_cost_cny" not in result.comparison
    assert all(point.status == "certified" for point in row.simulation.network)
    assert row.simulation.interval_certified == (True,) * 6
    assert row.first_forecast_excursion.model_dump() == {
        "second": 20, "subject": "wind_0", "constraint": "minute_availability",
    }
    if completed == 60:
        assert safety.stop is None and safety.unproven_minutes == 0
        archived = result.model_dump(mode="json", exclude={"execution_bill", "execution_network"})
        archived["executive_summary"]["optimized_economic_cost_cny"] = archived["executive_summary"].pop("reference_plan_cost_cny")
        restored = SimulationResult.model_validate_json(json.dumps(archived))
        assert restored.execution_bill.metered_charges == bill.metered_charges
        assert restored.execution_bill.comparison_input_sha256 is None
        assert restored.execution_network.basis == "archived_summary"
        assert all(not check.assessed_minutes for check in restored.execution_network.checks)
        assert restored.executive_summary.reference_plan_cost_cny == result.executive_summary.reference_plan_cost_cny
        gap = row.model_copy(update={"simulation": None})
        incomplete = result.single_execution.model_copy(update={
            "unified": proof.model_copy(update={"steps": (gap, *proof.steps[1:])}),
        })
        unmetered = optimized_execution_bill(incomplete, profile.study.purchase_price, 15,
                                            profile.study.storage_throughput_cny_per_mwh)
        assert unmetered.completed_minutes == 60 and unmetered.metered_minutes == 59
        assert unmetered.first_unmetered_minute == 0 and unmetered.metering_issue
        assert unmetered.full_period_cost_cny is None
        assert unmetered.full_period_purchased_mwh is None
        assert proof.status == "passed"
        assert row.external_continuation == "certified"
        successor = proof.plans[row.plan_index + 1]
        assert successor.start_step == 1 and proof.steps[1].before == row.after
        tracking = proof.plans[row.plan_index].tracking
        assert successor.tracking.deadline_step == tracking.deadline_step
        assert successor.tracking.guaranteed_until_step == tracking.guaranteed_until_step
    else:
        assert proof.status == "assumption_violated"
        assert row.external_continuation == "unproven"
        assert "renewable availability" in row.external_failure
        assert safety.unproven_minutes == 1 and safety.first_unproven.sample_second == 60
        assert safety.stop.stage == "execution" and safety.stop.at.reason == proof.reason
    verify_unified_execution(proof)


def mixed_storage_profile():
    profile = startup_profile("A", 2, 0.1)
    study = profile.study.model_dump()
    region = profile.region.model_dump()
    for key, initial, target in (("free", 1, None), ("return", 1, 1), ("zero", 0, 0)):
        study["storage"] += (dict(
            id=key, bus="load", power_mw=0.1, capacity_mwh=2, initial_mwh=initial,
            minimum_mwh=0, eta_charge=1, eta_discharge=1, terminal_mwh=target,
        ),)
        region["resources"].append(dict(id=key, name=key, node="load", kind="storage",
            capacity=0.1, energy_mwh=2, source="fixture"))
    study.update(rolling_horizon_intervals=1, terminal_energy_tolerance_mwh=0.001)
    return replace(profile, study=SingleFleetProfile.model_validate(study),
                   region=InventoryRegion.model_validate(region))


def test_clear_storage_target_survives_save_and_reopen(tmp_path):
    profile = mixed_storage_profile()
    source = fleet_source(("wind",))
    source["network"].update(members=["A"], regions=[profile.region.model_dump(mode="json")])
    source["fleet_profile"] = profile.study.model_dump(mode="json")
    path = "/api/research/cases/" + "d" * 32
    with running_client(create_app(root=tmp_path)) as client:
        saved = client.post(path, source)
        assert saved.status_code == 200, saved.body
        opened = client.get(path + "/draft")
        assert opened.status_code == 200, opened.body
        draft = opened.json()
        case = draft["case"]
        assert all("terminal_mwh" not in device for device in case["fleet_profile"]["storage"])
        events = case["storage_energy_events"]
        assert len(events) == 2
        assert {
            event["device_id"]: (
                event["event_type"], event["target"], event["deadline_minute"],
                event["target_mwh"], event["tolerance_mwh"],
            )
            for event in events
        } == {
            "return": ("storage_energy_target", "A", 60, 1.0, 0.001),
            "zero": ("storage_energy_target", "A", 60, 0.0, 0.001),
        }
        remaining = [event for event in events if event["device_id"] != "return"]
        case["storage_energy_events"] = remaining
        response = client.put(path + "?expected_revision=" + draft["input_sha256"], json=case)
        assert response.status_code == 200, response.body
        reopened = client.get(path + "/draft")
        assert reopened.status_code == 200, reopened.body
        reopened_case = reopened.json()["case"]
        assert reopened_case["storage_energy_events"] == remaining
        assert {
            device["id"]: device["initial_mwh"]
            for device in reopened_case["fleet_profile"]["storage"]
        } == {"free": 1.0, "return": 1.0, "zero": 0.0}


@pytest.mark.parametrize("cluster", [False, True])
def test_mixed_storage_targets_survive_rolling_execution(cluster):
    from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import ClusterFleetProfile

    profile = mixed_storage_profile()
    case = ClusterFleetProfile((("A", profile), ("B", startup_profile("B", 2, 0.1))),
                               6, 0.9, None, profile.revision) if cluster else profile
    result = run_simulation(ResearchSimulationRequest.model_validate({
        "scenario_type": "cluster_coordination" if cluster else "single_microgrid",
        "region": "A", "steps": 4, "storage_enabled": True, "sample_step_seconds": 10,
        "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
    }), input_case=case)
    if cluster:
        minute = next(s for s in result.cluster_execution.stages if s.stage == "minute")
        region_result = next(r for r in minute.regions if r.region == "A")
        final = {key: row[-1] for key, row in region_result.storage_energy_by_id_mwh.items()}
        planned = result.cluster_execution.stages[0].regions[0].storage_energy_by_id_mwh
        checks = [c for c in result.validation_items if c.code.startswith("STORAGE_TERMINAL_ENERGY:")]
        assert {c.code for c in checks} == {"STORAGE_TERMINAL_ENERGY:return", "STORAGE_TERMINAL_ENERGY:zero"}
        assert all(c.scope == "A" and c.passed and c.limit == 0.001 for c in checks)
    else:
        execution = result.single_execution
        assert execution.completed_minutes == 60
        assert execution.storage_terminal_targets_mwh == {"return": 1, "zero": 0}
        final = execution.last_completed_state.storage_energy_by_id_mwh
        assert [len(p.result.time_minutes) for p in execution.unified.economic_proposals] == [1] * 4
        planned = execution.unified.economic_proposals[-1].result.storage_energy_by_id_mwh
        assert execution.unified.hard_task.outcome == "met"
        assert execution.unified.hard_task.guarantee == "maintained"
        check = next(c for c in result.validation_items if c.code == "SINGLE_HARD_TASK")
        expected_error = max(abs(final["return"] - 1), abs(final["zero"]))
        assert check.actual == pytest.approx(expected_error) and check.limit == 0.001
        assert check.passed == (expected_error <= check.limit)
    assert 0 <= final["free"] < 0.99
    tolerance = profile.study.terminal_energy_tolerance_mwh + 1e-6
    assert planned["return"][-1] == pytest.approx(1, abs=tolerance)
    assert planned["zero"][-1] == pytest.approx(0, abs=tolerance)


def test_partial_measurement_is_fixed_while_reactive_power_is_calculated():
    profile = startup_profile("A", 1, 0.55, initial_p={"source": "measured", "value": 0.45})
    result = preview_fleet(profile, region="A", storage_enabled=False)
    startup = result.initial_network.startup
    assert result.initialization == "mixed_state" and startup.certified
    assert result.initial.p_mw == (0.45,)
    assert result.initial.q_mvar[0] > 0.27
    assert startup.sources["wind_0"].p_mw == "measured"
    assert startup.sources["wind_0"].q_mvar == "computed"


def test_failed_forecast_returns_unknown_plan_and_identifies_the_critical_minute():
    from dataclasses import replace

    profile = startup_profile("A", 1, 0.1)
    wind = profile.study.wind[0].model_copy(update={"available_mw": (0.0,) * 4, "reactive_limit_mvar": 0.0})
    study = profile.study.model_copy(update={
        "wind": (wind,), "q_load_mvar": ((0, 0.1), (0, 0.1), (0, 0.48), (0, 0.48)),
    })
    request = ResearchSimulationRequest.model_validate({
        "region": "A", "steps": 4, "disturbance": {"load_fraction": 0.02, "renewable_fraction": 0.01},
    })
    result = run_simulation(request, input_case=replace(profile, study=study))
    startup, check, *_ = result.validation_items
    assert result.computation_quality.reference_optimizations["optimized"]
    assert startup.passed and not check.passed and check.assessment_status == "unknown"
    assert check.code == "AC_NETWORK" and "分钟" in check.explanation and "0.9" in check.explanation
    assert result.comparison == {} and result.executive_summary.optimized_economic_cost_cny is None
    assert not result.timeseries and result.single_execution.completed_minutes == 0
    assert result.execution_bill.completed_minutes == 0
    assert result.execution_bill.metered_charges is None and result.execution_bill.full_period_cost_cny is None
    assert result.execution_network.stop.stage == "reference"
    assert result.execution_network.missing_point_minutes == 0


def test_explicit_device_violation_is_preserved_even_if_the_network_passes():
    profile = startup_profile("A", 1.4, 0, initial_p={"source": "measured", "value": 0.7},
                              initial_q={"source": "specified", "value": 0})
    result = preview_fleet(profile, region="A", storage_enabled=True)
    assert result.initial.p_mw == (0.7,) and result.initial_network.certificate.certified
    assert not result.initial_network.startup.certified
    assert "wind_0" in result.initial_network.startup.reason


@pytest.mark.parametrize("fixed", [False, True])
def test_cluster_startup_obeys_joint_limits_and_records_unavailable_results(tmp_path, fixed):
    specified = {"source": "specified", "value": 0}
    first = startup_profile("A", 1.2, 0.2, initial_q=specified, initial_p={"source": "measured", "value": 0.5})
    second = startup_profile("B", 1.2, 0.2, **({"initial_q": specified} if fixed else {}))
    case = cluster_source((first, second), 1.45, 0.995)
    path = "/api/research/cases/" + "b"*32
    with running_client(create_app(root=tmp_path)) as client:
        saved = client.post(path, case)
        assert saved.status_code == 200, saved.body
        revision = saved.json()["input_sha256"]
        options = {"expected_revision": revision, "request": {
            "scenario_type": "cluster_coordination", "region": "B", "steps": 4, "sample_step_seconds": 10,
            "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
        }}
        preview = client.post(path + "/initial-state?revision=" + revision, options)
        assert preview.status_code == 200, preview.body
        queued = client.post(path + "/runs", options)
        assert queued.status_code == 202, queued.body
        url = "/api/simulations/" + queued.json()["simulation_id"]
        deadline = monotonic() + 60
        while (job := client.get(url).json())["state"] in {"queued", "running"}:
            assert monotonic() < deadline, job
            sleep(0.1)
        assert job["state"] == "succeeded", job
        result = SimulationResult.model_validate_json(client.get(url + "/result").body)
        starts, inputs = planning_trace(client, url)
    safety = result.cluster_execution.safety
    a, b = safety.domain.regions
    assert preview.json()["initial_network"]["startup"] == b.startup.model_dump(mode="json")
    assert preview.json()["initial"] == b.initial.model_dump(mode="json")
    assert a.initial.p_mw == (0.5,) and a.initial.q_mvar == (0,)
    if fixed:
        assert not starts and not inputs
        assert not a.startup.certified and not b.startup.certified
        assert b.initial.q_mvar == (0,) and not safety.steps
        assert result.executive_summary.optimized_economic_cost_cny is None
        assert not result.executive_summary.overall_passed
    else:
        assert a.startup.certified and b.startup.certified
        assert b.initial.q_mvar[0] > 0.25
        assert a.startup.pcc_mw.high + b.startup.pcc_mw.high <= 1.45
        assert a.startup.sources["wind_0"].p_mw == "measured"


@pytest.mark.parametrize("fixed", [False, True])
def test_cluster_startup_certifies_the_opening_disturbance_envelope(fixed):
    from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import ClusterFleetProfile, preview_cluster_member
    from oilfield_energy.modules.studies.contracts import SecondInputPolicy

    source = fleet_source(("svg",))
    region = InventoryRegion.model_validate({**source["network"]["regions"][0], "id": "A"})
    study = source["fleet_profile"]
    study.update(p_load_mw=[[0, 1.0]] * 4, q_load_mvar=[[0, 0.325]] * 4,
                 purchase_price=[400] * 4, min_power_factor=0.95)
    study["svg"][0]["startup_mvar"] = 0 if fixed else None
    a = FleetProfile(SingleFleetProfile.model_validate(study), region, "a" * 64)
    b = startup_profile("B", 2, 0)
    cluster = ClusterFleetProfile((("A", a), ("B", b)), 8, 0.95, None, "c" * 64)
    sampling = SecondInputPolicy(step_seconds=10, load_fraction=0.02, renewable_fraction=0)

    preview = preview_cluster_member(cluster, "A", storage_enabled=True, solver_seconds=15,
                                     external_policy=sampling, events=())
    startup = preview.initial_network.startup
    assert startup.certified is not fixed
    if fixed:
        assert preview.initial.q_mvar == (0.0,)
        assert "power factor envelope" in startup.reason
    else:
        assert startup.proposal_method == "startup_reactive_balance"
        assert preview.initial.q_mvar == pytest.approx((0.2,))


def test_cluster_job_records_one_joint_solver_and_ac_replay_per_window(tmp_path):
    case = cluster_source(tuple(startup_profile(name, 2, 0.1) for name in ("A", "B")), 6, 0.9)
    path = "/api/research/cases/" + "c" * 32
    with running_client(create_app(root=tmp_path)) as client:
        saved = client.post(path, case)
        assert saved.status_code == 200, saved.body
        queued = client.post(path + "/runs", {"expected_revision": saved.json()["input_sha256"], "request": {
            "scenario_type": "cluster_coordination", "region": "A", "steps": 4, "sample_step_seconds": 10,
            "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
        }})
        assert queued.status_code == 202, queued.body
        url = "/api/simulations/" + queued.json()["simulation_id"]
        deadline = monotonic() + 60
        while (job := client.get(url).json())["state"] in {"queued", "running"}:
            assert monotonic() < deadline, job
            sleep(0.1)
        assert job["state"] == "succeeded", job
        revision = saved.json()["input_sha256"]
        result = client.get(f"{url}/result?case_id={'c' * 32}&case_revision={revision}")
        assert result.status_code == 200, result.body[:600]
        assert result.json()["metadata"]["research_run"]["case_revision"] == revision
        starts, inputs = planning_trace(client, url)
    assert [(e["source"], e["minute"]) for e in inputs] == [
        ("reference", 0), ("rolling", 15), ("rolling", 30), ("rolling", 45),
    ]
    assert [(e["minute"], e["node"]) for e in starts] == [
        (minute, node) for minute in (0, 15, 30, 45) for node in ("misocp", "scip", "ac_check")
    ]
    assert all(e["region"] is None for e in starts)


def test_finite_cluster_backup_crosses_a_failed_rolling_update(monkeypatch):
    from oilfield_energy.bootstrap.adapters import cluster_fleet
    from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import ClusterFleetProfile
    from oilfield_energy.workflows.cluster_execution.api import replay_cluster_safety, verify_cluster_continuation

    first = startup_profile("A", 2, 0.1)
    second = startup_profile("B", 2, 0.1)
    profile = ClusterFleetProfile((("A", first), ("B", second)), 8, 0.9, None, "a" * 64,
                                  backup_mode="finite_study")

    normal_plan = cluster_fleet.coordinate_fleet_window

    def fail_later(domain, ports, states, minute, seconds, **kwargs):
        if minute >= 15:
            raise TimeoutError("forced solver timeout")
        return normal_plan(domain, ports, states, minute, seconds, **kwargs)

    monkeypatch.setattr(cluster_fleet, "coordinate_fleet_window", fail_later)
    result = run_simulation(ResearchSimulationRequest(
        scenario_type="cluster_coordination", region="A", steps=4, sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=profile)
    stored = SimulationResult.model_validate_json(result.model_dump_json()).cluster_execution.safety
    assert not stored.failure
    assert stored.initial_continuation.valid_until_minute == 60
    assert not stored.initial_continuation.terminal_commands
    assert not stored.continuations
    assert verify_cluster_continuation(stored.domain, stored.initial_continuation) == 60
    assert len(stored.steps) == 60
    assert stored.steps[0].source == "economic"
    assert [(s.minute, s.source, s.reason) for s in stored.steps[15:17]] == [
        (minute, "backup", "forced solver timeout") for minute in range(15, 17)
    ]
    assert replay_cluster_safety(stored) == 60
    shortened = stored.initial_continuation.model_copy(update={"valid_until_minute": 59})
    with pytest.raises(ValueError, match="cover the declared finite study"):
        verify_cluster_continuation(stored.domain, shortened)


def test_minute_zero_event_and_measured_power_match_in_preview_and_run(tmp_path):
    source = fleet_source(("wind",))
    source["fleet_profile"]["wind"][0]["initial_p"] = {"source": "measured", "value": 0.2}
    source["execution_events"] = [{"event_id": "trip", "target": source["network"]["members"][0],
        "start_second": 0, "end_second": 20, "event_type": "wind_drop", "magnitude": 0}]
    path = "/api/research/cases/" + "c" * 32
    with running_client(create_app(root=tmp_path)) as client:
        saved = client.post(path, source)
        assert saved.status_code == 200, saved.body
        revision = saved.json()["input_sha256"]
        options = {"expected_revision": revision, "request": {
            "region": source["network"]["members"][0].upper(), "steps": 1, "sample_step_seconds": 10,
            "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
        }}
        preview = client.post(path+"/initial-state?revision="+revision, options)
        assert preview.status_code == 200, preview.body
        initial = preview.json()
        assert initial["initial"]["p_mw"] == [0.2]
        assert initial["initial_network"]["observation"]["generation"][0]["minimum_available_mw"] == 0
        assert not initial["initial_network"]["startup"]["certified"]
        queued = client.post(path+"/runs", options)
        assert queued.status_code == 202, queued.body
        url = "/api/simulations/" + queued.json()["simulation_id"]
        deadline = monotonic() + 60
        while (job := client.get(url).json())["state"] in {"queued", "running"}:
            assert monotonic() < deadline, job
            sleep(0.1)
        assert job["state"] == "succeeded", job
        execution = client.get(url+"/result").json()["single_execution"]
        assert execution["completed_minutes"] == 0
        assert execution["initial_network"] == initial["initial_network"]
