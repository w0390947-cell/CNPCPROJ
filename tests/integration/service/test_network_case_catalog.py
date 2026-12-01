"""Network cases use the normal case catalog and retain their sourced member inputs."""

from urllib.error import HTTPError
from datetime import datetime
import sys
from time import monotonic, sleep
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4
import json

import pytest

from oilfield_energy.web_api import create_app
from oilfield_energy.bootstrap.adapters.inventory_fleet import InventoryBaseline, prepare_inventory_baseline
from oilfield_energy.bootstrap.adapters.research_catalog import ResearchCatalog
from oilfield_energy.workflows.research_case.contracts_inventory import (
    NetworkInventory, NetworkResearchCase, SavedNetworkMember,
)
from tests.support.http_client import running_client
from tests.support.network_inventory import catalog, seed_legacy_case
from tools.import_network_cases import install, main, upgrade_saved


def test_single_profile_runs_with_load_event_external_target_and_disturbance(tmp_path):
    source = catalog()
    region = source["regions"][0]
    for device in region["resources"]:
        if device["kind"] == "pv":
            device["capacity"] = 1000
    pack = NetworkInventory.model_validate(source)
    root = tmp_path / "jobs"
    with running_client(create_app(root=root)) as client:
        baseline = InventoryBaseline(
            datetime.fromisoformat("2026-11-25T11:00:00+08:00"), residual_load_pf=1.0,
        )
        member, *_ = install(pack, urlsplit(client.base).port, baseline=baseline)
        event = {
            "event_id": "demand_step", "event_type": "load_surge", "time_axis": "clock_minute",
            "target": "A", "start": 675, "end": 690, "magnitude": 1.1,
        }
        disturbance = {"seed": 8, "correlation_seconds": 30, "load_fraction": 0.001, "renewable_fraction": 0.002}
        response = client.post(f"/api/research/cases/{member.case_id}/runs", {
            "experiment": {}, "pcc_target": [0.2, 0.0],
            "request": {
                "region": "A", "steps": 4, "sample_step_seconds": 10,
                "storage_enabled": False, "events": [event], "disturbance": disturbance,
            },
        })
        assert response.status_code == 202, response.body
        job_id = response.json()["simulation_id"]
        path = f"/api/simulations/{job_id}"
        deadline = monotonic() + 90
        while True:
            status = client.get(path).json()
            if status["state"] not in {"queued", "running"}:
                break
            assert monotonic() < deadline, status
            sleep(0.1)
        assert status["state"] == "succeeded", status
        frozen = client.get(f"/api/research/runs/{job_id}/input").json()
        assert frozen["pcc_target"] == [0.2, 0.0]
        result = client.get(path + "/result").json()
        assert result["request"]["disturbance"] == disturbance
        expected = [0.54, 0.594, 0.54, 0.54]
        assert [point["load_mw"] for point in result["timeseries"]] == pytest.approx(expected)
    run = result["single_execution"]
    snapshot = json.loads(run["input_record"]["input_snapshot_json"])
    assert snapshot["external_pcc_target"] == [0.2, 0.0]
    proof = run["unified"]
    assert proof["tracking_status"] == proof["target_admission_status"] == "passed"
    assert len(proof["steps"]) == 60


def test_cluster_baseline_uses_ordinary_submission_and_freezes_member_inputs(tmp_path):
    pack = NetworkInventory.model_validate(catalog())
    root = tmp_path / "jobs"
    with running_client(create_app(root=root)) as client:
        port = urlsplit(client.base).port
        baseline = InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00"))
        entries = install(pack, port, baseline=baseline)
        cluster = entries[-1]
        options = client.get("/api/research/cases?cluster=true").json()["cases"]
        selected = next(row for row in options if row["case_id"] == cluster.case_id)
        event = {
            "event_id": "demand_step", "event_type": "load_surge", "time_axis": "clock_minute",
            "target": "A", "start": 675, "end": 690, "magnitude": 1.1,
        }
        disturbance = {"seed": 8, "correlation_seconds": 30, "load_fraction": 0.001, "renewable_fraction": 0.002}
        rejected = client.post(f"/api/research/cases/{cluster.case_id}/runs", {
            "request": {"scenario_type": "cluster_coordination", "region": "A", "steps": 4,
                        "solver": {"formulation": "legacy_milp"}},
        })
        assert rejected.status_code == 422, rejected.body
        response = client.post(f"/api/research/cases/{cluster.case_id}/runs", {
            "experiment": {}, "expected_revision": selected["input_sha256"],
            "request": {
                "name": "multi-device cluster", "scenario_type": "cluster_coordination",
                "region": "A", "steps": 4, "sample_step_seconds": 10,
                "events": [event], "disturbance": disturbance,
                "solver": {"quality_policy": "quality-first-v1"},
            },
        })
        assert response.status_code == 202, response.body
        job_id = response.json()["simulation_id"]
        path = f"/api/simulations/{job_id}"
        deadline = monotonic() + 90
        while True:
            status = client.get(path).json()
            if status["state"] not in {"queued", "running"}:
                break
            assert monotonic() < deadline, status
            sleep(0.1)
        assert status["state"] == "succeeded", status
        result = client.get(path + "/result").json()
        assert result["metadata"]["dataset_sha256"] == selected["input_sha256"]
        assert result["request"]["disturbance"] == disturbance
        assert result["computation_quality"]["reference_optimizations"]["optimized"]
        tie = next(item for item in result["validation_items"] if item["code"] == "INTERREGION_TIE_FLOW")
        assert tie["assessment_status"] == "not_computed" and "tie" in tie["explanation"]
        assert not result["executive_summary"]["overall_passed"]
        execution = result["cluster_execution"]
        assert execution["algorithm_version"] == "fleet-joint-interval-v1"
        assert len(execution["safety"]["steps"]) == 60
        a, b = execution["safety"]["steps"][-1]["after"]
        assert set(a["storage_energy_mwh"]) == {"pcs_a", "pcs_b"}
        assert b["storage_energy_mwh"] == {}
        source = client.get(f"/api/research/runs/{job_id}/input").json()
        assert source["research_version"] == 4
        assert len(source["member_inputs"]) == 2


@pytest.mark.parametrize("cluster", [False, True])
def test_renewable_event_reaches_actual_execution_after_the_nominal_plan(tmp_path, cluster):
    pack = NetworkInventory.model_validate(catalog())
    with running_client(create_app(root=tmp_path / "jobs")) as client:
        baseline = InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00"))
        entries = install(pack, urlsplit(client.base).port, baseline=baseline)
        original = entries[-1] if cluster else entries[0]
        case = client.get(f"/api/research/cases/{original.case_id}").json()
        study = case["fleet_profile"] if not cluster else client.get(
            f"/api/research/cases/{entries[0].case_id}"
        ).json()["fleet_profile"]
        pv = study["pv"][0]
        event = {
            "event_id": "pv-after-start", "event_type": "pv_drop", "target": "a",
            "start_second": 23, "end_second": 125, "magnitude": 0.5, "device_id": pv["id"],
        }
        case["title"] = "秒级突变执行回归"
        case["execution_events"] = [event]
        route = f"/api/research/cases/{uuid4().hex}"
        saved = client.post(route, json=case)
        assert saved.status_code == 200, saved.body
        submitted = client.post(route + "/runs", json={"request": {
            "scenario_type": "cluster_coordination" if cluster else "single_microgrid",
            "region": "A", "steps": 4, "sample_step_seconds": 10,
            "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
        }})
        assert submitted.status_code == 202, submitted.body
        job = submitted.json()["simulation_id"]
        path = f"/api/simulations/{job}"
        deadline = monotonic() + 110
        while True:
            status = client.get(path).json()
            if status["state"] not in {"queued", "running"}:
                break
            assert monotonic() < deadline, status
            sleep(0.1)
        assert status["state"] == "succeeded", status
        reply = client.get(path + "/result")
        assert reply.status_code == 200, reply.body
        result = reply.json()
        assert result["request"].get("sample_step_seconds", 1) == 1
        if cluster:
            execution = result["cluster_execution"]
            batch = client.get(path + "/live").json()
            events = list(batch["events"])
            while batch["more"]:
                batch = client.get(f"{path}/live?stream={batch['stream']}&after={batch['cursor']}").json()
                events.extend(batch["events"])
            assert [e["sequence"] for e in events] == list(range(1, len(events) + 1))
            assert events[0]["kind"] == "cluster_initial"
            assert events[0]["domain"] == execution["safety"]["domain"]
            assert events[0]["policy"] == execution["policy"]
            assert next(e["points"] for e in events if e["kind"] == "cluster_reference") == result["cluster_timeseries"]
            windows = {e["window"]["start_minute"]: e["window"] for e in events if e["kind"] == "cluster_window"}
            assert list(windows.values()) == execution["rolling_updates"]
            cycles = [e for e in events if e["kind"] == "cluster_cycle"]
            assert [e["step"] for e in cycles] == execution["safety"]["steps"]
            minute = next(s for s in execution["stages"] if s["stage"] == "minute")
            for region in minute["regions"]:
                for i, completed in enumerate(region["time_minutes"]):
                    cycle = cycles[int(completed) - 1]
                    assert cycle["minute"] == completed
                    assert cycle["pcc"][region["region"]] == [
                        region["p_mw"][i], region["q_mvar"][i],
                        region["p_target_samples_mw"][i], region["q_target_samples_mvar"][i],
                    ]
            row = execution["safety"]["steps"][0]
            a, b = [trace["external"] for trace in row["simulation"]]
            assert not b.get("event_ids")
            assert result["cluster_timeseries"][0]["aggregate_renewable_mw"] == pytest.approx(
                sum(execution["stages"][0]["regions"][0]["resource_p_mw"][device["id"]][0]
                    for device in study["pv"])
            )
            tie = next(item for item in result["validation_items"] if item["code"] == "INTERREGION_TIE_FLOW")
            assert tie["assessment_status"] == "not_computed"
            assert not result["executive_summary"]["overall_passed"]
            assert len(cycles) == 60 and not execution["safety"]["failure"]
        else:
            run = result["single_execution"]
            a = run["unified"]["steps"][0]["simulation"]["external"]
            assert result["timeseries"][0]["pv_available_mw"] == pytest.approx(
                sum(device["available_mw"][0] for device in study["pv"])
            )
        column = a["resource_ids"].index(pv["id"])
        assert a["event_ids"] == [event["event_id"]]
        assert a["samples"][22]["available_mw"][column] == pv["available_mw"][0]
        assert a["samples"][23]["available_mw"][column] == 0.5 * pv["available_mw"][0]


def test_cluster_rejects_ambiguous_run_identifiers_before_it_enters_the_catalog(tmp_path):
    pack = catalog()
    pack["members"] = ["zone-a", "zone_a"]
    for member, region in zip(pack["members"], pack["regions"], strict=True):
        region["id"] = member
    pack["ties"][0].update(first_region="zone-a", second_region="zone_a")
    with running_client(create_app(root=tmp_path / "jobs")) as client:
        baseline = InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00"))
        with pytest.raises(HTTPError) as failure:
            install(NetworkInventory.model_validate(pack), urlsplit(client.base).port, baseline=baseline)
        assert failure.value.code == 422
        assert "重名" in failure.value.read().decode("utf-8")


def test_install_reopen_and_member_integrity(tmp_path):
    pack = NetworkInventory.model_validate(catalog())
    baseline = InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00"))
    regions = [prepare_inventory_baseline(region, baseline)[0] for region in pack.regions]
    root = tmp_path / "jobs"
    installed_ids = set()
    for _ in range(2):
        with running_client(create_app(root=root)) as client:
            before_install = client.get("/api/research/cases").json()["cases"]
            assert {
                row["case_id"] for row in before_install if row["intervals"] == baseline.periods
            } == installed_ids
            members_and_cluster = install(pack, urlsplit(client.base).port, baseline=baseline)
            installed_ids = {row.case_id for row in members_and_cluster}
            cases = client.get("/api/research/cases").json()["cases"]
            entries = [entry for entry in cases if entry["case_id"] in installed_ids]
            assert {row["case_id"]: row["input_sha256"] for row in entries} == {
                row.case_id: row.input_sha256 for row in members_and_cluster
            }
            assert all(entry["start"] == baseline.start.isoformat() for entry in entries)
            cluster = members_and_cluster[-1]
            saved = client.get("/api/research/cases/" + cluster.case_id).json()
            assert saved["network"] == pack.model_copy(update={"regions": regions}).model_dump(mode="json")
            for region, pin, member in zip(
                regions,
                saved["member_cases"],
                members_and_cluster[:-1],
                strict=True,
            ):
                assert pin == {
                    "case_id": member.case_id,
                    "input_sha256": member.input_sha256,
                }
                single = client.get("/api/research/cases/" + member.case_id).json()
                assert single["network"]["regions"] == [region.model_dump(mode="json")]

            broken_path = "/api/research/cases/" + uuid4().hex
            saved["member_cases"][0]["input_sha256"] = "0" * 64
            assert client.post(broken_path, saved).status_code == 422
            assert client.get(broken_path).status_code == 404
            numeric = client.get("/api/research/cases?cluster=false").json()["cases"]
            assert all("intervals" in entry for entry in numeric)


def test_field_catalog_visibility(tmp_path):
    with running_client(create_app(root=tmp_path / "jobs")) as client:
        entries = install(
            NetworkInventory.model_validate(catalog()), urlsplit(client.base).port,
            baseline=InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00")),
        )
        directory = client.base + "/api/research/cases"
        headers = {"Origin": "https://example.invalid"}
        with urlopen(Request(directory, headers=headers), timeout=10) as response:
            assert not {
                item["case_id"] for item in json.load(response)["cases"]
            }.intersection(entry.case_id for entry in entries)
        saved_url = directory + "/" + entries[-1].case_id
        with urlopen(saved_url, timeout=10) as response:
            assert "no-store" in response.headers["Cache-Control"]
            payload = response.read()
        with pytest.raises(HTTPError) as denied:
            urlopen(Request(saved_url, headers=headers), timeout=10)
        assert denied.value.code == 404
        with pytest.raises(HTTPError) as denied:
            urlopen(
                Request(directory + "/" + uuid4().hex, payload, headers=headers),
                timeout=10,
            )
        assert denied.value.code == 422


@pytest.mark.parametrize("start", [[], ["--baseline-start", "2026-11-25T11:00:00"]])
def test_import_requires_an_explicit_zoned_start(monkeypatch, capsys, start):
    monkeypatch.setattr(sys, "argv", ["import_network_cases", "inventory.json", *start])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "--baseline-start" in capsys.readouterr().err


def test_legacy_cases_join_the_catalog_after_upgrade(tmp_path):
    root = tmp_path / "jobs"
    directory = root / "research-versions"
    pack = NetworkInventory.model_validate(catalog())
    singles = [NetworkResearchCase(
        version="research-network-v1",
        title=region.title,
        network=pack.model_copy(update={"title": region.title, "members": [region.id],
                                        "regions": [region], "ties": []}),
        member_cases=[],
    ) for region in pack.regions]
    entries = [seed_legacy_case(directory, uuid4().hex, case) for case in singles]
    cluster = NetworkResearchCase(
        version="research-network-v1", title=pack.title, network=pack,
        member_cases=[SavedNetworkMember(case_id=row.case_id, input_sha256=row.input_sha256) for row in entries],
    )
    entries.append(seed_legacy_case(directory, uuid4().hex, cluster))
    ids = {row.case_id for row in entries}
    with running_client(create_app(root=root)) as client:
        base = "/api/research/cases"
        paths = [base, base + "?cluster=false", base + "?cluster=true"]
        for path in paths:
            assert not ids.intersection(row["case_id"] for row in client.get(path).json()["cases"])
        raw = singles[0].model_dump(mode="json")
        case_path = f"{base}/{entries[0].case_id}"
        assert client.get(case_path).json() == raw
        assert client.get(case_path + "/draft").status_code == 422
        rejected = client.post(f"{base}/{uuid4().hex}", raw)
        assert rejected.status_code == 422
        assert "可运行的仿真输入" in rejected.json()["detail"]
        assert client.post(case_path + "/runs", {"request": {"region": "A", "steps": 4}}).status_code == 422

        baseline = InventoryBaseline(datetime.fromisoformat("2026-11-25T11:00:00+08:00"))
        assert len(upgrade_saved(directory, baseline)) == len(entries)
        assert upgrade_saved(directory, baseline) == []
        persisted = ResearchCatalog(directory)
        assert all(persisted.has_network_revision(row.case_id, row.input_sha256) for row in entries)
        modeled = {row["case_id"]: row for row in client.get(base).json()["cases"] if row["case_id"] in ids}
        assert set(modeled) == ids
        assert all(row["start"] == baseline.start.isoformat() for row in modeled.values())
        revision = modeled[entries[0].case_id]["input_sha256"]
        rejected = client.put(case_path + "?expected_revision=" + revision, json=raw)
        assert rejected.status_code == 422
        assert client.get(case_path + "/draft").json()["input_sha256"] == revision
