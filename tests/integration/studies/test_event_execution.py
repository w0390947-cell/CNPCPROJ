"""Retired simulations remain readable as files but are unavailable through Web."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from tests.support.http_client import running_client

from oilfield_energy.job_manager import JobStatus, utc_now, write_job_status
from oilfield_energy.service import SimulationRequest, SimulationResult, run_simulation
from oilfield_energy.web_api import create_app


def event(kind):
    communication = kind.startswith("communication_")
    return {
        "event_id": "old-event",
        "event_type": kind,
        "target": "SC",
        "time_axis": "coordination_iteration" if communication else "clock_minute",
        "start": 3,
        "end": 8,
        "magnitude": 1.0,
    }


@pytest.mark.parametrize("kind", [
    "communication_outage", "communication_packet_loss", "pv_surge", "wind_surge",
])
def test_retired_event_evidence_round_trips_but_cannot_be_submitted(kind):
    fixture = Path(__file__).resolve().parents[3] / "web/frontend/tests/fixtures/synthetic-single-result.json"
    payload = json.loads(fixture.read_bytes())
    payload["request"]["events"] = [event(kind)]
    result = SimulationResult.model_validate(payload)
    restored = SimulationResult.model_validate_json(result.model_dump_json())
    assert restored.request.events == result.request.events
    assert restored.request.events[0].event_type == kind
    with pytest.raises(ValidationError):
        run_simulation(restored.request)
    copied = SimulationRequest().model_copy(update={"events": result.request.events})
    with pytest.raises(ValidationError):
        run_simulation(copied)


@pytest.mark.parametrize("archived_options", [
    {"communication_loss_probability": 0.05, "communication_max_delay_iterations": 2},
    {"communication_loss_probability": 0.0, "communication_max_delay_iterations": 0},
])
def test_ordinary_requests_can_read_inert_archived_default_values(archived_options):
    from oilfield_energy.service import SimulationRequestRecord

    record = SimulationRequestRecord().model_dump(mode="json") | {
        **archived_options,
        "communication_outage_region": "YA_B",
        "communication_outage_start_iteration": 12,
        "communication_outage_end_iteration": 22,
    }
    assert SimulationRequest.model_validate(record) == SimulationRequest()


def test_web_rejects_fault_requests_and_hides_retired_history(tmp_path):
    root = tmp_path / "sessions"
    with running_client(create_app(root)) as client:
        options = {"scenario_type": "cluster_coordination", "steps": 4}
        now = utc_now()

        def save(number, request, *, frozen=False):
            job_id = f"{number:032x}"
            directory = root / job_id
            directory.mkdir()
            write_job_status(directory, JobStatus(
                simulation_id=job_id, name=f"Archived {number}", state="succeeded",
                created_at=now, updated_at=now, result_available=True,
            ))
            record = {"research_version": 1, "request": request} if frozen else request
            (directory / "request.json").write_text(json.dumps(record), encoding="utf-8")
            return job_id, directory

        legacy_scenario = {**options, "scenario_type": "communication_fault"}
        legacy_event = {**options, "events": [event("communication_outage")]}
        legacy = [
            save(1, legacy_scenario),
            save(2, legacy_event, frozen=True),
        ]
        normal, _ = save(3, options, frozen=True)
        for request in (legacy_scenario, legacy_event, options | {"communication_loss_probability": 0.5}):
            assert client.post("/api/simulations", json=request).status_code == 422

        assert [row["simulation_id"] for row in client.get(
            "/api/simulations/history?scenario=cluster_coordination"
        ).json()] == [normal]
        assert [row["simulation_id"] for row in client.get("/api/research/runs").json()] == [normal]
        assert client.get(f"/api/simulations/{normal}").status_code == 200

        for job_id, directory in legacy:
            base = f"/api/simulations/{job_id}"
            original = (directory / "request.json").read_bytes()
            (directory / "result.json").write_bytes(b"archived result")
            for suffix in ("", "/result", "/live", "/algorithm-trace"):
                assert client.get(base + suffix).status_code == 404
            assert client.post(base + "/cancel", json={}).status_code == 404
            assert client.get(f"/api/research/runs/{job_id}/input").status_code == 404
            with pytest.raises(InvalidStatus) as closed:
                with connect(client.base.replace("http:", "ws:") + base + "/stream"):
                    pytest.fail("The retired task opened a WebSocket")
            assert closed.value.response.status_code == 403
            assert (directory / "request.json").read_bytes() == original
            assert (directory / "result.json").read_bytes() == b"archived result"
