"""Run scheduled commands through the normal single and cluster execution paths."""

from dataclasses import replace
from time import monotonic, sleep
from uuid import uuid4

import pytest

from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import ClusterFleetProfile
from oilfield_energy.bootstrap.adapters.single_interval import IntervalNumericalPorts
from oilfield_energy.modules.studies.contracts import DeviceCommandEvent
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.web_api import create_app
from oilfield_energy.workflows.cluster_execution.api import replay_cluster_safety
from oilfield_energy.workflows.research_case.contracts_inventory import (
    NetworkResearchCase,
)
from oilfield_energy.workflows.single_execution.api import verify_unified_execution
from tests.integration.service.test_storage_energy_events import energy_profiles
from tests.support.http_client import running_client


def command(region, *, start=2, duration=2, power=-0.08):
    return DeviceCommandEvent(
        event_type="device_pq_command",
        event_id=f"command-{start}",
        target=region,
        device_id="pcs_a",
        start_minute=start,
        validity_minutes=duration,
        p_mw=power,
        q_mvar=0,
    )


@pytest.mark.parametrize("cluster", [False, True])
def test_command_admission_rejection_and_expiry(cluster):
    periods = 4 if cluster else 1
    _, profiles = energy_profiles(periods)
    profiles = tuple(
        (
            name,
            replace(
                profile,
                storage_energy_events=(),
                device_command_events=(
                    command(profile.region.id),
                    command(profile.region.id, start=5, duration=1, power=100),
                )
                if index == 0
                else (),
            ),
        )
        for index, (name, profile) in enumerate(profiles)
    )
    request = ResearchSimulationRequest(
        scenario_type="cluster_coordination" if cluster else "single_microgrid",
        region="A",
        steps=periods,
        sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    )
    profile = (
        ClusterFleetProfile(profiles, 10, 0.95, None, "0" * 64)
        if cluster
        else profiles[0][1]
    )
    result = run_simulation(request, input_case=profile)
    proof = (
        result.cluster_execution.safety if cluster else result.single_execution.unified
    )
    assert len(proof.steps) == periods * 15, proof.failure if cluster else proof.reason
    rows = proof.steps
    for minute in (2, 3):
        (receipt,) = rows[minute].device_command_receipts
        assert receipt.accepted, receipt.reason
        assert receipt.applied_p_mw == pytest.approx(-0.08)
        before = rows[minute].before[0] if cluster else rows[minute].before
        assert abs(receipt.actual_p_mw + 0.08) < abs(before.p_mw[0] + 0.08)
        assert (
            receipt.status in ("executing", "reached")
            if minute == 2
            else receipt.status in ("expired", "reached")
        )
        assert (
            rows[minute].source if cluster else rows[minute].disposition
        ) == "scheduled_command"
    assert not rows[4].device_command_receipts
    assert rows[4].before == rows[3].after
    assert (rows[4].source if cluster else rows[4].disposition) != "scheduled_command"
    (rejected,) = rows[5].device_command_receipts
    assert rejected.status == "rejected"
    assert not rejected.accepted and rejected.applied_p_mw != 100
    if cluster:
        assert replay_cluster_safety(proof) == periods * 15
    else:
        assert [w.start_minute for w in proof.planning_windows] == [0, 4, 6]
        assert proof.expected_automatic_windows == set()
        assert proof.target_admission_status == proof.tracking_status == "not_assessed"
        verify_unified_execution(proof)


def test_single_command_hands_actual_state_back_to_planning_and_admission():
    _, profiles = energy_profiles(4)
    profile = profiles[0][1]
    case = replace(profile, storage_energy_events=(), device_command_events=(
        command(profile.region.id, start=2, duration=2, power=-0.3),
    ))
    request = ResearchSimulationRequest(region="A", steps=4, sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0})
    result = run_simulation(request, input_case=case)
    proof = result.single_execution.unified
    assert proof.status == "passed", proof.reason
    assert [w.start_minute for w in proof.planning_windows] == [0, 4, 15, 30, 45]
    assert [w.execution_end_minute for w in proof.planning_windows] == [4, 15, 30, 45, 60]
    assert proof.planning_windows[0].admission_note
    assert [r.step for r in proof.steps if r.disposition == "scheduled_command"] == [2, 3]
    plan = proof.economic_proposals[1]
    assert plan.start_step == 4 and plan.initial == proof.steps[3].after
    assert plan.result.time_minutes[0] == 4
    assert all(minute % 15 == 0 for minute in plan.result.time_minutes[1:])
    path = next(check for check in plan.result.checks if check.code == "NOMINAL_PATH_AC")
    assert path.actual == path.limit == proof.planning_windows[1].end_minute - 4
    assert proof.expected_automatic_windows == {(4, 15), (15, 30), (30, 45), (45, 60)}
    admission = proof.target_admissions[0]
    assert admission.accepted, admission.reason
    assert (admission.start_step, admission.end_step, admission.plan.tracking.deadline_step) == (4, 15, 14)
    assert all(row.tracking_committed is False for row in proof.steps[:4])
    assert proof.steps[13].tracking_due
    assert proof.tracking_status == proof.target_admission_status == "passed"
    verify_unified_execution(proof)


def test_release_solve_failure_is_recorded_without_reviving_an_old_target(monkeypatch):
    _, profiles = energy_profiles(2)
    profile = profiles[0][1]
    case = replace(profile, storage_energy_events=(), device_command_events=(command(profile.region.id),))
    original = IntervalNumericalPorts.propose

    def fail_at_release(ports, step, state, **kwargs):
        if step == 4:
            raise ValueError("injected planning failure")
        return original(ports, step, state, **kwargs)

    monkeypatch.setattr(IntervalNumericalPorts, "propose", fail_at_release)
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=2, sample_step_seconds=10, disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=case)
    proof = result.single_execution.unified
    release = proof.planning_windows[1]
    assert (release.start_minute, release.status, release.reason) == (4, "unavailable", "injected planning failure")
    assert all(row.tracking_committed is False for row in proof.steps[4:15])
    assert [a.start_step for a in proof.target_admissions] == [15]
    assert proof.target_admission_status == "not_assessed"
    assert proof.status == "passed"
    verify_unified_execution(proof)


def test_adjacent_commands_release_once_before_grid_and_preserve_storage_clock():
    _, profiles = energy_profiles(2)
    profile = profiles[0][1]
    checkpoint = profile.storage_energy_events[0].model_copy(update={
        "deadline_minute": 23, "target_mwh": 1.0, "tolerance_mwh": 0.05,
    })
    case = replace(profile, storage_energy_events=(checkpoint,), device_command_events=(
        command(profile.region.id, start=8, duration=2),
        command(profile.region.id, start=10, duration=4),
    ))
    result = run_simulation(ResearchSimulationRequest(
        region="A", steps=2, sample_step_seconds=10, disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=case)
    proof = result.single_execution.unified
    assert proof.status == "passed", proof.reason
    assert [w.start_minute for w in proof.planning_windows] == [0, 14, 15]
    proposal = next(p for p in proof.economic_proposals if p.start_step == 14)
    assert proposal.result.time_minutes == (14, 15)
    assert len(proposal.pq_witness.commands[0]) == 1
    assert proposal.initial == proof.steps[13].after
    assert result.storage_energy_event_results[0].status == "met"
    verify_unified_execution(proof)


def test_editor_preserves_commands_in_composition_and_rejects_device_conflicts(
    tmp_path,
):
    pack, profiles = energy_profiles(4)
    with running_client(create_app(root=tmp_path / "jobs")) as client:
        ids = [uuid4().hex for _ in profiles]
        for index, (case_id, (_, profile)) in enumerate(
            zip(ids, profiles, strict=True)
        ):
            region = profile.region
            case = NetworkResearchCase(
                version="research-network-v1",
                title=f"Command member {region.id}",
                portable=True,
                network=pack.model_copy(
                    update={"members": [region.id], "regions": [region], "ties": []}
                ),
                fleet_profile=profile.study,
                member_cases=[],
                device_command_events=(command(region.id),) if index == 0 else (),
            )
            response = client.post(
                f"/api/research/cases/{case_id}", case.model_dump(mode="json")
            )
            assert response.status_code == 200, response.body
        draft = client.post(
            "/api/research/clusters/draft",
            {
                "title": "Command events",
                "case_ids": ids,
                "cluster_import_limit_mw": 10,
            },
        )
        assert draft.status_code == 200, draft.body
        content = draft.json()
        (event,) = content["device_command_events"]
        assert event["device_id"] == "pcs_a"
        event["validity_minutes"] = 3
        path = f"/api/research/cases/{uuid4().hex}"
        bad = {
            **content,
            "device_command_events": [event, {**event, "event_id": "overlapping"}],
        }
        assert client.post(path, bad).status_code == 422
        bad = {**content, "device_command_events": [{**event, "device_id": "absent"}]}
        assert client.post(path, bad).status_code == 422
        assert client.post(path, content).status_code == 200
        assert client.get(path + "/draft").json()["case"]["device_command_events"] == [
            event
        ]
        single_event = command(profiles[0][1].region.id).model_dump(mode="json")
        for case_path, scenario, expected_event in (
            (f"/api/research/cases/{ids[0]}", "single_microgrid", single_event),
            (path, "cluster_coordination", event),
        ):
            reply = client.post(
                case_path + "/runs",
                {
                    "request": {
                        "scenario_type": scenario,
                        "region": "A",
                        "steps": 4,
                        "sample_step_seconds": 10,
                        "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
                    }
                },
            )
            assert reply.status_code == 202, reply.body
            simulation_id = reply.json()["simulation_id"]
            frozen = client.get(f"/api/research/runs/{simulation_id}/input").json()
            assert frozen["case"]["device_command_events"] == [expected_event]
            job = f"/api/simulations/{simulation_id}"
            until = monotonic() + 120
            while (status := client.get(job).json())["state"] in ("queued", "running"):
                assert monotonic() < until, status
                sleep(0.1)
            assert status["state"] == "succeeded", status
            result = client.get(job + "/result").json()
            if scenario == "single_microgrid":
                steps = result["single_execution"]["unified"]["steps"]
                assert [
                    step["step"]
                    for step in steps
                    if step.get("device_command_receipts")
                ] == [2, 3]
            else:
                steps = result["cluster_execution"]["safety"]["steps"]
                assert [
                    step["minute"]
                    for step in steps
                    if step.get("device_command_receipts")
                ] == [2, 3, 4]
