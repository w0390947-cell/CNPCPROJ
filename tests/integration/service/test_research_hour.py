"""Regression coverage for independent storage and the normal Web case route."""

import json
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep

import pytest

from oilfield_energy.bootstrap.adapters.research_hour import run_hour_study
from oilfield_energy.web_api import create_app
from oilfield_energy.service import SimulationResult
from oilfield_energy.workflows.research_case.contracts_hour import HourStudyInput
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase
from tests.support.http_client import running_client
from tests.support.network_inventory import catalog, seed_legacy_case


def test_three_storage_hour_adopts_independent_schedules(tmp_path: Path):
    slack = {"bus_id": "pcc", "name": "Upstream", "nominal_voltage_kv": 35}
    sites = ("one", "two", "three")
    buses = [slack, *[dict(slack, bus_id=key, name=key) for key in sites]]
    lines = [
        {
            "branch_id": key,
            "from_bus_id": "pcc",
            "to_bus_id": key,
            "kind": "line",
            "r_pu": 0.003,
            "x_pu": 0.012,
            "s_max_mva": 10.0,
        }
        for key in sites
    ]
    root = tmp_path / "jobs"
    with running_client(create_app(root=root)) as client:
        case_id = "f" * 32
        path = "/api/research/cases/" + case_id
        network = catalog()
        network["regions"] = network["regions"][:1]
        network["members"] = ["a"]
        network["ties"] = []
        region = network["regions"][0]
        region["nodes"] = [
            {
                "id": bus["bus_id"],
                "station": bus["name"],
                "name": bus["name"],
                "voltage_kv": 35,
            }
            for bus in buses
        ]
        region["branches"] = [
            {
                "name": key,
                "start": "pcc",
                "end": key,
                "source": "fixture",
                "rating_mva": None,
            }
            for key in sites
        ]
        region["resources"] = [
            {
                "id": key,
                "name": key,
                "node": key,
                "kind": "storage",
                "capacity": 1,
                "energy_mwh": 2,
                "source": "fixture",
            }
            for key in sites
        ]
        entry = seed_legacy_case(
            root / "research-versions", case_id,
            NetworkResearchCase.model_validate({
                "version": "research-network-v1", "title": "hour fixture",
                "network": network, "member_cases": [],
            }),
        )
        assert client.get(path + "/hour-study").json() is None

        study = HourStudyInput(
            schema_version="research-hour-v1",
            source_case_id=case_id,
            source_input_sha256=entry.input_sha256,
            source_pack_sha256="1" * 64,
            start="2025-09-01T08:00:00+08:00",
            step_minutes=15,
            periods=4,
            network={
                "network_id": "hour",
                "pcc_bus_id": "pcc",
                "base_mva": 10.0,
                "buses": buses,
                "branches": lines,
                "operating_modes": [{"mode_id": "normal", "description": "Fixture"}],
                "default_operating_mode_id": "normal",
                "provenance": {
                    "source": "fixture",
                    "dataset_version": "fixture",
                    "synthetic": True,
                },
            },
            excluded_nodes=(),
            wind=(),
            pv=(),
            storage=tuple(
                {
                    "id": key,
                    "name": key,
                    "bus": key,
                    "power_mw": 1.0,
                    "capacity_mwh": 2.0,
                    "initial_mwh": 1.0,
                    "minimum_mwh": 0.2,
                    "eta_charge": 0.95,
                    "eta_discharge": 0.95,
                }
                for key in sites
            ),
            p_load_mw=((0, 2, 2, 2),) * 4,
            q_load_mvar=((0, 0.2, 0.3, 0.4),) * 4,
            measured={},
            assumptions={},
            purchase_price=(400, 400, 800, 800),
            min_power_factor=0.9,
            pcc_max_mw=15,
            min_voltage_pu=0.95,
            max_voltage_pu=1.05,
            storage_throughput_cny_per_mwh=25,
            solver_seconds=15,
        )
        raw = study.model_dump_json().encode()
        result = run_hour_study(study, sha256(raw).hexdigest())
        assert result.passed
        assert len(result.dispatched_flow) == 4
        assert "baseline_flow" not in result.model_dump()
        assert {s.bus for s in result.storage} == set(sites)
        for schedule in result.storage:
            assert max(schedule.discharge_mw[2:]) > 0.1
            assert schedule.end_mwh[-1] == pytest.approx(0.2, abs=1e-5)
        report = root / "research-versions" / "hourly" / case_id / "current.json"
        inputs = report.parent / result.study_input_sha256 / "inputs.json"
        inputs.parent.mkdir(parents=True)
        inputs.write_bytes(raw)
        historical = result.model_dump(mode="json")
        historical["schema_version"] = "research-hour-result-v1"
        historical["baseline_flow"] = historical["dispatched_flow"]
        original = json.dumps(historical)
        report.write_text(original, encoding="utf-8")
        opened = client.get(path + "/draft").json()
        updated = client.put(
            path + "?expected_revision=" + opened["input_sha256"],
            json={**opened["case"], "title": "hour fixture updated"},
        )
        assert updated.status_code == 200, updated.body
        assert client.get(path).json()["title"] == "hour fixture updated"
        assert client.get(path + "/hour-study").json() == result.model_dump(mode="json")
        assert report.read_text(encoding="utf-8") == original
        (option,) = client.get("/api/research/hour-cases").json()
        assert option["case_id"] == case_id
        assert option["title"] == "hour fixture"
        assert option["input_sha256"] == result.study_input_sha256
        assert (
            client.post(path + "/hour-runs", {"input_sha256": "0" * 64}).status_code
            == 422
        )
        response = client.post(
            path + "/hour-runs", {"input_sha256": option["input_sha256"]}
        )
        assert response.status_code == 202, response.body
        queued = response.json()
        job_id = queued["simulation_id"]
        assert queued["result_kind"] == "hourly_dispatch"
        deadline = monotonic() + 40
        while True:
            state = client.get("/api/simulations/" + job_id).json()
            if state["state"] not in {"queued", "running"}:
                break
            assert monotonic() < deadline, state
            sleep(0.05)
        assert state["state"] == "succeeded", state
        history = client.get(
            "/api/simulations/history?scenario=single_microgrid"
        ).json()
        saved_entry = next(row for row in history if row["simulation_id"] == job_id)
        assert saved_entry["state"] == "succeeded"
        assert saved_entry["name"] == "hour fixture · 1 小时调度"
        saved_run = client.get("/api/research/runs/" + job_id + "/hour-study").json()
        assert saved_run == result.model_dump(mode="json")
        frozen = client.get("/api/research/runs/" + job_id + "/hour-input").json()
        assert frozen["simulation_id"] == job_id
        assert frozen["study_input_sha256"] == saved_run["study_input_sha256"]
        assert frozen["study"] == study.model_dump(mode="json")
        assert set(frozen["active_branch_ids"]) == set(sites)

        # The standard view can read the old interval results without manufacturing execution.
        archived = client.get("/api/simulations/" + job_id + "/result")
        assert archived.status_code == 200, archived.body[:600]
        archive = SimulationResult.model_validate_json(archived.body)
        assert archive.metadata.profile_kind == "archived_interval_dispatch"
        assert archive.single_execution.status == "not_computed"
        assert archive.single_execution.unified is None
        assert len(archive.timeseries) == study.periods
        assert (
            archive.timeseries[0].p_grid_optimized_mw
            == saved_run["dispatched_flow"][0]["pcc_p_mw"]
        )

        selected = next(
            row
            for row in client.get("/api/research/cases?cluster=false").json()["cases"]
            if row["case_id"] == case_id
        )
        assert selected["fixed_profile"]
        assert selected["input_sha256"] == updated.json()["input_sha256"]
        request = {
            "experiment": {},
            "request": {
                "name": selected["title"],
                "region": selected["regions"][0],
                "steps": selected["intervals"],
                "sample_step_seconds": 10,
            },
        }
        preview = client.post(
            path + "/initial-state?revision=" + selected["input_sha256"], request
        )
        assert preview.status_code == 200, preview.body
        assert set(preview.json()["initial"]["storage_energy_mwh"]) == set(sites)
        response = client.post(path + "/runs", request)
        assert response.status_code == 202, response.body
        submitted = response.json()
        assert submitted.get("result_kind") is None
        normal_id = submitted["simulation_id"]
        result_path = "/api/simulations/" + normal_id
        deadline = monotonic() + 120
        while True:
            status = client.get(result_path).json()
            if status["state"] not in {"queued", "running"}:
                break
            assert monotonic() < deadline, status
            sleep(0.1)
        assert status["state"] == "succeeded", status
        receipt = client.get("/api/research/runs/" + normal_id + "/input").json()
        assert receipt["revision"] == selected["input_sha256"]
        assert receipt["profile_sha256"] == sha256(receipt["profile_json"].encode()).hexdigest()
        assert receipt["case"]["fleet_profile"]["purchase_price"] == list(study.purchase_price)
        latest = client.get(result_path + "/result")
        assert latest.status_code == 200, latest.body[:1000]
        result = SimulationResult.model_validate_json(latest.body)
        execution = result.single_execution
        assert execution is not None and execution.completed_minutes == 60
        assert execution.storage_terminal_targets_mwh == {}
        assert all(item.code != "SINGLE_HARD_TASK" for item in result.validation_items)
        assert execution.unified is not None
        assert set(execution.last_completed_state.storage_energy_by_id_mwh) == set(
            sites
        )
        assert execution.unified.steps[0].simulation.device.step_seconds == 10
        assert any(
            row["simulation_id"] == normal_id
            for row in client.get(
                "/api/simulations/history?scenario=single_microgrid"
            ).json()
        )

        from urllib.error import HTTPError
        from urllib.request import Request, urlopen

        for private_path in (
            result_path,
            result_path + "/result",
            result_path + "/live",
            "/api/research/runs/" + normal_id + "/input",
        ):
            try:
                urlopen(
                    Request(
                        client.base + private_path,
                        headers={"X-Forwarded-For": "192.0.2.1"},
                    ),
                    timeout=5,
                )
            except HTTPError as exc:
                assert exc.code == 404
            else:
                raise AssertionError("local research disclosure")
