"""Scheduled PCS energy participates in the numerical model and actual execution."""

from datetime import datetime
from dataclasses import replace
from time import monotonic, sleep
from uuid import uuid4

import pytest

from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import ClusterFleetProfile
from oilfield_energy.bootstrap.adapters.inventory_fleet import InventoryBaseline, prepare_inventory_baseline
from oilfield_energy.bootstrap.adapters.single_fleet_input import FleetProfile
from oilfield_energy.modules.studies.contracts import DeviceCommandEvent
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.web_api import create_app
from oilfield_energy.workflows.cluster_execution.api import replay_cluster_safety
from oilfield_energy.workflows.single_execution.api import verify_unified_execution
from oilfield_energy.workflows.research_case.api import editor_energy_events
from oilfield_energy.workflows.research_case.contracts import StorageEnergyEvent
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkInventory, NetworkResearchCase
from tests.support.network_inventory import catalog
from tests.support.http_client import running_client


def energy_profiles(periods=1):
    source = catalog()
    source["regions"][0]["resources"] = [
        item for item in source["regions"][0]["resources"] if item["id"] == "pcs_a"
    ]
    pack = NetworkInventory.model_validate(source)
    baseline = InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00"), periods=periods)
    profiles = []
    for region in pack.regions:
        nodes, study = prepare_inventory_baseline(region, baseline)
        study = study.model_copy(update={"p_load_mw": ((1.5,),) * periods, "q_load_mvar": ((0.0,),) * periods})
        events = tuple(
            StorageEnergyEvent(
                event_id=f"energy-{minute}", event_type="storage_energy_target",
                target=region.id, device_id="pcs_a", deadline_minute=minute,
                target_mwh=target, tolerance_mwh=0.001,
            )
            for minute, target in ((4, 1.006), (9, 0.998)) if study.storage
        )
        profiles.append((region.id.upper(), FleetProfile(study, nodes, "0" * 64, storage_energy_events=events)))
    return pack, tuple(profiles)


@pytest.mark.parametrize("cluster", [False, True])
def test_same_pcs_follows_two_energy_events_inside_one_interval(cluster):
    periods = 4 if cluster else 1
    _, profiles = energy_profiles(periods)
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination" if cluster else "single_microgrid",
        region="A", steps=periods, sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    )
    profile = ClusterFleetProfile(profiles, 10, 0.95, None, "0" * 64) if cluster else profiles[0][1]
    result = run_simulation(request, input_case=profile)
    rows = result.storage_energy_event_results
    assert rows is not None and tuple(row.deadline_minute for row in rows) == (4, 9)
    assert [row.status for row in rows] == ["met", "met"], result.executive_summary
    assert rows[0].actual_mwh > 1 > rows[1].actual_mwh
    if cluster:
        assert replay_cluster_safety(result.cluster_execution.safety) == periods * 15
    else:
        proof = result.single_execution.unified
        assert proof.target_admission_status == proof.tracking_status == "not_applicable"
        assert result.executive_summary.overall_passed
        assert all(not row.tracking_due for row in proof.steps)
        verify_unified_execution(proof)


@pytest.mark.parametrize("periods,external", [(4, None), (1, (1.5, 0.0))])
def test_storage_schedule_and_pcc_obligations_use_the_same_windows(periods, external):
    profile = replace(energy_profiles(periods)[1][0][1], pcc_target=external)
    live = []
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=periods, sample_step_seconds=10, disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=profile, live_callback=lambda event: live.append(event["window"])
       if event["kind"] == "planning_window" else None)
    proof = result.single_execution.unified
    assert len(proof.steps) == 15 * periods and proof.status == "passed"
    assert [e.status for e in result.storage_energy_event_results] == ["met", "met"]
    assert all(row.tracking_committed is False for row in proof.steps[:15])
    assert live[1] == proof.planning_windows[0].model_dump(mode="json")
    admission = next(c for c in result.validation_items if c.code == "SINGLE_TARGET_ACCEPTANCE")
    if external is None:
        assert "未建立 PCC 跟踪承诺" in live[1]["admission_note"]
        assert [(a.start_step, a.end_step) for a in proof.target_admissions if a.accepted] == [(15, 30), (30, 45), (45, 60)]
        assert admission.actual == admission.limit == 3
        assert proof.tracking_status == proof.target_admission_status == "passed"
        assert result.executive_summary.overall_passed
    else:
        assert proof.expected_automatic_windows == {(0, 15)}
        assert (admission.actual, admission.limit, admission.assessment_status) == (0, 1, "unknown")
        assert "外部 PCC 目标未获" in admission.explanation and "外部 PCC 目标未获" in live[1]["admission_note"]
        assert proof.tracking_status == proof.target_admission_status == "not_assessed"
        assert not result.executive_summary.overall_passed
        assert "外部 PCC 目标未获证" in result.executive_summary.headline
    verify_unified_execution(proof)


def test_storage_proposal_reads_only_complete_distinct_end_events_without_rounding():
    profile = energy_profiles()[1][0][1]
    original = profile.storage_energy_events[0]
    terminal = original.model_copy(update={
        "deadline_minute": 15, "target_mwh": 0.9999999999984013, "tolerance_mwh": 1e-6,
    })
    scheduled = replace(profile, storage_energy_events=(terminal,))
    assert scheduled.terminal_event_targets() == {"pcs_a": terminal.target_mwh}
    assert scheduled.energy_events() == (terminal,)
    for events in (None, (), (original,), (original, terminal), (terminal, terminal),
                   (terminal.model_copy(update={"device_id": "another"}),)):
        assert replace(profile, storage_energy_events=events).terminal_event_targets() == {}


def test_terminal_only_event_retains_its_joint_tracking_obligation():
    profile = energy_profiles()[1][0][1]
    terminal = profile.storage_energy_events[0].model_copy(update={
        "deadline_minute": 15, "target_mwh": 1.0, "tolerance_mwh": 0.05,
    })
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=1, sample_step_seconds=10, disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=replace(profile, storage_energy_events=(terminal,)))
    proof = result.single_execution.unified
    assert proof.expected_automatic_windows == {(0, 15)}
    assert proof.tracking_status == proof.target_admission_status == "passed"
    assert result.storage_energy_event_results[0].status == "met"
    verify_unified_execution(proof)


@pytest.mark.parametrize("start,duration,power,reactive,decision", [
    (0, 3, 0.3, 0, "shorten"), (0, 3, 0.3, 0.05, "shorten"),
    (0, 2, 0.01, 0, "accept"), (3, 1, 0.3, 0, "reject"),
])
def test_command_preserves_both_future_storage_deadlines(start, duration, power, reactive, decision):
    profile = energy_profiles()[1][0][1]
    if reactive:
        pcs = profile.study.storage[0].model_copy(update={"apparent_mva": 1.2, "reactive_limit_mvar": 0.25})
        profile = replace(profile, study=profile.study.model_copy(update={"storage": (pcs,)}))
    event = DeviceCommandEvent(event_type="device_pq_command", event_id="discharge", target=profile.region.id,
                               device_id="pcs_a", start_minute=start, validity_minutes=duration, p_mw=power, q_mvar=reactive)
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=1, sample_step_seconds=10, disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=replace(profile, device_command_events=(event,)))
    proof = result.single_execution.unified
    assert proof.terminal_proof_digest and proof.domain.finite_backup is None and len(proof.steps) == 15
    assert result.executive_summary.overall_passed and proof.target_admission_status == "not_applicable"
    assert [(r.deadline_minute, r.status) for r in result.storage_energy_event_results] == [(4, "met"), (9, "met")]
    receipts = [r for step in proof.steps for r in step.device_command_receipts]
    receipt = receipts[0]
    if decision == "accept":
        assert len(receipts) == duration and all(r.accepted and r.applied_p_mw == power for r in receipts)
    else:
        assert "pcs_a" in receipt.reason and "第 4 分钟" in receipt.reason
        assert len(receipts) == 1
        if decision == "shorten":
            assert receipt.accepted and receipt.status == "released_early"
            assert receipt.request.p_mw == power and 0 < receipt.applied_p_mw < power
            assert receipt.applied_q_mvar == reactive
            assert "交回自动控制" in receipt.reason
            assert all(step.disposition != "scheduled_command" for step in proof.steps[1:duration])
        else:
            assert not receipt.accepted and receipt.status == "rejected"
    verify_unified_execution(type(proof).model_validate_json(proof.model_dump_json()))


def test_command_keeps_deadlines_of_other_storage_devices():
    profile = energy_profiles()[1][0][1]
    second_storage = profile.study.storage[0].model_copy(update={"id": "pcs_b"})
    second_resource = profile.region.resources[0].model_copy(update={"id": "pcs_b"})
    event = profile.storage_energy_events[0].model_copy(update={
        "event_id": "b5", "device_id": "pcs_b", "deadline_minute": 5, "target_mwh": 1.002, "tolerance_mwh": 0.003,
    })
    command = DeviceCommandEvent(event_type="device_pq_command", event_id="discharge", target=profile.region.id,
                                 device_id="pcs_a", start_minute=0, validity_minutes=3, p_mw=0.3, q_mvar=0)
    case = replace(profile, study=profile.study.model_copy(update={
        "storage": (*profile.study.storage, second_storage), "p_load_mw": ((3.0,),),
    }), region=profile.region.model_copy(update={"resources": (*profile.region.resources, second_resource)}),
                   storage_energy_events=(*profile.storage_energy_events, event), device_command_events=(command,))
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=1, sample_step_seconds=10, disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=case)
    assert {(r.device_id, r.deadline_minute, r.status) for r in result.storage_energy_event_results} == {
        ("pcs_a", 4, "met"), ("pcs_b", 5, "met"), ("pcs_a", 9, "met"),
    }
    verify_unified_execution(result.single_execution.unified)


def test_command_protects_a_terminal_only_energy_task():
    profile = energy_profiles()[1][0][1]
    terminal = profile.storage_energy_events[0].model_copy(update={
        "deadline_minute": 15, "target_mwh": 1.0, "tolerance_mwh": 0.005,
    })
    command = DeviceCommandEvent(event_type="device_pq_command", event_id="discharge", target=profile.region.id,
                                 device_id="pcs_a", start_minute=0, validity_minutes=3, p_mw=0.3, q_mvar=0)
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=1, sample_step_seconds=10, disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=replace(profile, storage_energy_events=(terminal,), device_command_events=(command,)))
    proof = result.single_execution.unified
    assert proof.domain.storage_plan_scope is None and proof.terminal_proof_digest
    assert proof.hard_task.guarantee == "maintained" and proof.hard_task.outcome == "met"
    assert result.storage_energy_event_results[0].status == "met"
    verify_unified_execution(proof)


def test_protected_command_can_return_to_a_certified_schedule_when_rolling_solve_fails(monkeypatch):
    from oilfield_energy.workflows.single_execution.api import RollingPlanner

    def unavailable(self, window, state):
        raise ValueError("injected rolling planning failure")

    monkeypatch.setattr(RollingPlanner, "obtain", unavailable)
    profile = energy_profiles()[1][0][1]
    command = DeviceCommandEvent(event_type="device_pq_command", event_id="discharge", target=profile.region.id,
                                 device_id="pcs_a", start_minute=0, validity_minutes=3, p_mw=0.3, q_mvar=0)
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=1, sample_step_seconds=10, disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=replace(profile, device_command_events=(command,)))
    proof = result.single_execution.unified
    assert proof.status == "passed" and not proof.economic_proposals
    assert proof.steps[0].device_command_receipts[0].accepted
    assert all(s.disposition in ("backup", "terminal") for s in proof.steps[1:])
    assert [r.status for r in result.storage_energy_event_results] == ["met", "met"]
    verify_unified_execution(proof)


@pytest.mark.parametrize("horizon,deadline,lengths", [
    (1, 59, [60, 45, 30, 15]),
    (1, 9, [15, 15, 15, 15]),
    (2, None, [30, 30, 30, 15]),
])
def test_rolling_horizon_matches_numerical_and_live_evidence(horizon, deadline, lengths):
    _, profiles = energy_profiles(4)
    case = profiles[0][1]
    events = () if deadline is None else (
        case.storage_energy_events[0].model_copy(update={"deadline_minute": deadline, "target_mwh": 1.0, "tolerance_mwh": 0.05}),
    )
    case = replace(case, study=case.study.model_copy(update={"rolling_horizon_intervals": horizon}), storage_energy_events=events)
    live = []
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=4, sample_step_seconds=10, disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=case, live_callback=lambda event: live.append(event["window"]) if event["kind"] == "planning_window" else None)
    execution = result.single_execution
    proof = execution.unified
    assert execution.policy.horizon_minutes == 15 * horizon
    assert execution.completed_minutes == 60
    assert [w.end_minute - w.start_minute for w in proof.planning_windows] == lengths
    assert [w.source for w in proof.planning_windows] == ["reference" if deadline == 59 else "rolling"] + ["rolling"] * 3
    assert len(live) == 8
    for i, (w, p) in enumerate(zip(proof.planning_windows, proof.economic_proposals, strict=True)):
        assert w.configured_minutes == 15 * horizon and w.start_minute == i * 15
        assert w.storage_deadline_minute == (deadline if deadline is not None and deadline > w.start_minute else None)
        assert w.status == "available" and w.end_minute == p.result.time_minutes[-1] + 15
        assert live[2 * i]["status"] == "planning" and live[2 * i + 1] == w.model_dump(mode="json")
    verify_unified_execution(proof)


def test_old_period_end_target_migrates_once_and_can_be_deleted():
    pack, profiles = energy_profiles()
    original = profiles[0][1]
    study = original.study.model_copy(update={
        "storage": (original.study.storage[0].model_copy(update={"terminal_mwh": 1.1}),),
        "terminal_energy_tolerance_mwh": 0.05,
    })
    case = NetworkResearchCase(
        version="research-network-v1", title="Legacy storage goals",
        network=pack.model_copy(update={"members": ["a"], "regions": [original.region], "ties": []}),
        fleet_profile=study, member_cases=[],
    )
    draft = editor_energy_events(case)
    (event,) = draft.storage_energy_events
    assert (event.deadline_minute, event.target_mwh, event.tolerance_mwh) == (15, 1.1, 0.05)
    assert case.fleet_profile.storage[0].terminal_mwh == 1.1
    assert draft.fleet_profile.storage[0].terminal_mwh is None
    assert editor_energy_events(draft) == draft
    assert editor_energy_events(draft.model_copy(update={"storage_energy_events": ()})).storage_energy_events == ()


def test_ordinary_catalog_composes_and_edits_member_energy_events(tmp_path):
    pack, profiles = energy_profiles(4)
    with running_client(create_app(root=tmp_path / "jobs")) as client:
        member_ids = [uuid4().hex for _ in profiles]
        for case_id, (_, profile) in zip(member_ids, profiles, strict=True):
            case = NetworkResearchCase(
                version="research-network-v1", title=f"Member {profile.region.id}", portable=True,
                network=pack.model_copy(update={
                    "members": [profile.region.id], "regions": [profile.region], "ties": [],
                }),
                fleet_profile=profile.study, member_cases=[], storage_energy_events=profile.storage_energy_events,
            )
            response = client.post(f"/api/research/cases/{case_id}", case.model_dump(mode="json"))
            assert response.status_code == 200, response.body
        draft = client.post("/api/research/clusters/draft", {
            "title": "Storage events", "case_ids": member_ids, "cluster_import_limit_mw": 10,
        })
        assert draft.status_code == 200, draft.body
        saved = draft.json()
        events = saved["storage_energy_events"]
        assert [e["deadline_minute"] for e in events] == [4, 9]
        events[0]["deadline_minute"] = 6
        path = f"/api/research/cases/{uuid4().hex}"
        bad = {**saved, "storage_energy_events": [*events, {**events[0], "event_id": "duplicate-time"}]}
        assert client.post(path, bad).status_code == 422
        response = client.post(path, saved)
        assert response.status_code == 200, response.body
        opened = client.get(path + "/draft").json()["case"]
        assert opened["storage_energy_events"] == events
        member = client.get(f"/api/research/cases/{member_ids[0]}/draft").json()["case"]
        assert [e["deadline_minute"] for e in member["storage_energy_events"]] == [4, 9]
        submitted = client.post(path + "/runs", {
            "request": {
                "scenario_type": "cluster_coordination", "region": "A", "steps": 4,
                "sample_step_seconds": 10, "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
            },
        })
        assert submitted.status_code == 202, submitted.body
        job_id = submitted.json()["simulation_id"]
        frozen = client.get(f"/api/research/runs/{job_id}/input")
        assert frozen.status_code == 200 and frozen.json()["case"]["storage_energy_events"] == events
        job = f"/api/simulations/{job_id}"
        deadline = monotonic() + 120
        while (status := client.get(job).json())["state"] in ("queued", "running"):
            assert monotonic() < deadline, status
            sleep(0.1)
        assert status["state"] == "succeeded", status
        result = client.get(job + "/result").json()
        assert [(row["deadline_minute"], row["status"]) for row in result["storage_energy_event_results"]] == [
            (6, "met"), (9, "met"),
        ]
