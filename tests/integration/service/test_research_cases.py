"""Exercise the same research routes used by the editor and the worker boundary."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from urllib.parse import urlencode
import json

from tests.support.http_client import running_client
import pytest

from oilfield_energy.bootstrap.adapters.research_case import load_frozen_input
from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import ClusterFleetProfile
from oilfield_energy.bootstrap.adapters.research_catalog import freeze_network
from oilfield_energy.bootstrap.adapters.simulation_input import load_simulation_input
from oilfield_energy.bootstrap.adapters.single_fleet_input import FleetProfile
from oilfield_energy.workflows.research_case.api import editor_energy_events, freeze
from oilfield_energy.workflows.research_case.contracts import ResearchCase
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase
from oilfield_energy.web_api import create_app
from oilfield_energy.bootstrap.research_lab import FrozenRun, ResearchLab
from oilfield_energy.bootstrap.adapters.research_case import compile_case, inspect_case, template
from oilfield_energy.modules.reporting.api import public_record
from tests.support.session_launcher import fixture_launcher


@pytest.fixture
def client(tmp_path):
    with running_client(
        create_app(
            root=tmp_path / "jobs",
            worker_launcher=fixture_launcher(tmp_path / "blocked"),
        )
    ) as c:
        yield c


def csv_curve(quantity, target, values, unit="kW"):
    return {
        "filename": quantity + ".csv",
        "region": "SC",
        "target": target,
        "quantity": quantity,
        "unit": unit,
        "step_minutes": 15,
        "csv": "minute,value\n"
        + "\n".join(f"{i * 15},{v}" for i, v in enumerate(values)),
    }


@pytest.mark.parametrize("kind", ["pv_surge", "wind_surge"])
def test_retired_event_is_readable_in_frozen_input_and_rejected_by_submission_routes(client, kind):
    case = template("SC", False)
    revision = client.post("/api/research/preflight?publish=true", json=case.model_dump(mode="json")).json()["revision"]
    request = {
        "region": "SC", "steps": case.regions[0].intervals,
        "events": [{"event_id": "old", "event_type": kind, "target": "SC",
                    "time_axis": "clock_minute", "start": 0, "end": 15, "magnitude": 1.35}],
    }
    run = {"request": request, "revision": revision, "experiment": {}}
    frozen = FrozenRun.model_validate({**run, "case": case, "code_sha256": "0" * 64})
    assert frozen.model_dump(mode="json")["request"]["events"][0]["event_type"] == kind
    for route, body in (("/api/simulations", request), ("/api/research/runs", run)):
        response = client.post(route, json=body)
        assert response.status_code == 422
        assert "event_type" in str(response.json()["detail"])


@pytest.mark.parametrize("version", [1, 3, 4])
def test_retired_comparison_is_discarded_without_rewriting_history(client, tmp_path, version):
    cluster = version == 4
    cases = client.get(f"/api/research/cases?cluster={str(cluster).lower()}").json()["cases"]
    regions = ["SC", "YA_B", "YA_C"] if cluster else ["SC"]
    case = next(item for item in cases if item["regions"] == regions)
    if version != 1:
        route = f"/api/research/cases/{case['case_id']}/runs"
        identity = {}
    else:
        route = "/api/research/runs"
        source = client.get(f"/api/research/cases/{case['case_id']}").json()
        identity = {"revision": source["source_recipe_sha256"]}
    legacy_text = {
        "question": "归档问题",
        "requirement": "归档要求",
        "criterion": "归档判据",
    }
    comparison = {"comparison_factor": "events", "factor": "负荷事件对照"}
    submission = {
        **identity,
        "request": {
            "region": "SC",
            "steps": case["intervals"],
            "scenario_type": "cluster_coordination" if cluster else "single_microgrid",
        },
        "experiment": {**comparison, **legacy_text},
    }

    response = client.post(route, json=submission)
    assert response.status_code == 202, response.body
    job_id = response.json()["simulation_id"]
    archive = tmp_path / "jobs" / job_id / "request.json"
    payload = json.loads(archive.read_bytes())
    assert "experiment" not in payload
    record_url = f"/api/research/runs/{job_id}/input"
    current = client.get(record_url)
    assert current.status_code == 200, current.body
    assert current.json()["experiment"] == {"factor": "", "comparison_factor": "none"}

    # Recreate the original shape of an already saved historical task.
    payload["experiment"] = {**comparison, **legacy_text}
    historical = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    archive.write_bytes(historical)
    record = client.get(record_url)
    assert record.status_code == 200, record.body
    assert record.json()["experiment"] == comparison
    assert record.json()["research_version"] == version
    if version == 3:
        assert record.json()["case"]["fleet_profile"]["safe_start"] is True
    assert record.json()["request"] == current.json()["request"]
    assert archive.read_bytes() == historical


def test_single_initial_preview_uses_selected_revision_and_settings_without_starting_a_run(client):
    cases = client.get("/api/research/cases?cluster=false").json()["cases"]
    case = next(item for item in cases if item["regions"] == ["SC"])
    route = f"/api/research/cases/{case['case_id']}/initial-state"
    revision = case["input_sha256"]
    request = {
        "region": "SC", "steps": case["intervals"], "storage_enabled": False,
        "disturbance": {"load_fraction": 0.01, "renewable_fraction": 0},
    }
    body = {"request": request}
    response = client.post(f"{route}?revision={revision}", json=body)
    assert response.status_code == 200, response.body
    preview = response.json()
    assert preview["revision"] == revision
    network = preview["network"]
    state = preview["initial"]
    resources = preview["devices"]["resources"]
    assert not any(resource["kind"] == "storage" for resource in resources)
    assert state["storage_energy_mwh"] == {}
    evidence = preview["initial_network"]
    assert evidence["startup"]["certified"]
    assert [load["bus"] for load in evidence["observation"]["loads"]] == network["buses"]
    assert len(evidence["certificate"]["voltage_bounds"]) == len(network["buses"])
    assert len(evidence["certificate"]["branch_current_pu_bounds"]) == len(network["branches"])
    assert len(evidence["branch_sending_p_mw_bounds"]) == len(network["branches"])
    assert evidence["branch_sending_p_mw_bounds"][0]["low"] > 0
    assert evidence["active_loss_mw"]["high"] > 0

    request["disturbance"] = {"load_fraction": 0, "renewable_fraction": 0}
    changed = client.post(f"{route}?revision={revision}", json=body)
    assert changed.status_code == 200, changed.body
    assert changed.json()["initial_network"]["observation"]["loads"] != evidence["observation"]["loads"]
    assert client.post(f"{route}?revision={'0' * 64}", json=body).status_code == 422
    assert client.get("/api/research/runs").json() == []


def test_manual_fleet_preflight_route_is_removed(client):
    route = "/api/research/fleet-preflight"
    assert client.post(route, json={}).status_code == 404


def test_saved_load_event_is_used_for_preview_and_frozen_run(client):
    cases = "/api/research/cases"
    seed = next(row for row in client.get(cases + "?cluster=false").json()["cases"]
                if row["regions"] == ["SC"])
    source = client.get(f"{cases}/{seed['case_id']}").json()
    event = {"event_id": "morning", "event_type": "load_surge", "time_axis": "clock_minute",
             "target": source["network"]["members"][0], "start": 0, "end": 15, "magnitude": 1.25}
    route = f"{cases}/{'9' * 32}"
    draft = {**source, "title": "保存负荷事件", "events": [event]}
    invalid = {**draft, "events": [{**event, "start": 1, "end": 3}]}
    assert client.post(route, json=invalid).status_code == 422
    saved = client.post(route, json=draft)
    assert saved.status_code == 200, saved.body
    revision = saved.json()["input_sha256"]
    assert revision != freeze_network(NetworkResearchCase.model_validate({**draft, "events": []}))[0]
    frozen_case = client.get(route).json()
    assert frozen_case["events"][0]["magnitude"] == 1.25
    body = {"experiment": {}, "request": {"region": "SC", "steps": seed["intervals"],
                                           "disturbance": {"load_fraction": 0, "renewable_fraction": 0}}}
    base = client.post(f"{cases}/{seed['case_id']}/initial-state?revision={seed['input_sha256']}", json=body)
    changed = client.post(f"{route}/initial-state?revision={revision}", json=body)
    assert base.status_code == changed.status_code == 200

    def load(preview):
        return sum(row["p_mw"]["low"] for row in preview["initial_network"]["observation"]["loads"])

    assert load(changed.json()) == pytest.approx(1.25 * load(base.json()))
    assert client.get("/api/research/runs").json() == []
    conflicting = {**body, "request": {**body["request"], "events": [{**event, "target": "SC", "magnitude": 1.5}]}}
    assert client.post(f"{route}/runs", json=conflicting).status_code == 422
    started = client.post(f"{route}/runs", json={**body, "expected_revision": revision})
    assert started.status_code == 202, started.body
    frozen = client.get(f"/api/research/runs/{started.json()['simulation_id']}/input").json()
    assert frozen["revision"] == revision
    assert frozen["case"]["events"] == frozen_case["events"]
    assert [(row["event_id"], row["target"], row["magnitude"]) for row in frozen["request"]["events"]] == [
        ("morning", "SC", 1.25),
    ]


def test_execution_events_are_frozen_separately_from_planning_inputs(client):
    cases = "/api/research/cases"
    catalog = client.get(cases + "?cluster=false").json()["cases"]
    seed = next(row for row in catalog if row["regions"] == ["SC"])
    peer = next(row for row in catalog if row["regions"] == ["YA_B"])
    source = client.get(f"{cases}/{seed['case_id']}/draft").json()["case"]
    wind = source["fleet_profile"]["wind"][0]["id"]
    shock = {
        "event_type": "wind_drop", "event_id": "wind-at-23s", "target": "SC",
        "start_second": 23, "end_second": 31, "device_id": wind, "magnitude": 0.5,
    }
    random = {
        "event_type": "random_disturbance", "event_id": "jitter", "target": "SC",
        "start_second": 40, "end_second": 60, "seed": 2048, "load_fraction": 0.01,
    }
    route = f"{cases}/{'9' * 32}"
    draft = {**source, "title": "执行事件样例", "execution_events": [shock, random]}
    for event in (
        {**shock, "device_id": "absent"},
        {**shock, "end_second": 23},
        {**shock, "magnitude": 1.1},
        {**random, "load_fraction": None},
    ):
        assert client.post(route, json={**draft, "execution_events": [event]}).status_code == 422
    assert client.post(route, json={
        **draft, "execution_events": [random, {**random, "event_id": "overlap"}],
    }).status_code == 422
    saved = client.post(route, json=draft)
    assert saved.status_code == 200, saved.body
    opened = client.get(f"{route}/draft").json()["case"]
    body = {"request": {"region": "SC", "steps": seed["intervals"]}}
    base = client.post(
        f"{cases}/{seed['case_id']}/initial-state?revision={seed['input_sha256']}", json=body,
    )
    changed = client.post(f"{route}/initial-state?revision={saved.json()['input_sha256']}", json=body)
    assert base.status_code == changed.status_code == 200
    assert changed.json()["initial_network"] == base.json()["initial_network"]
    assert opened["fleet_profile"] == source["fleet_profile"]
    options = {"request": {"region": "SC", "steps": seed["intervals"], "sample_step_seconds": 10}}
    submitted = client.post(route + "/runs", json=options)
    assert submitted.status_code == 202, submitted.body
    job = submitted.json()["simulation_id"]
    frozen = client.get(f"/api/research/runs/{job}/input").json()
    assert frozen["request"]["sample_step_seconds"] == 1
    assert not frozen["request"]["events"]
    assert frozen["case"]["execution_events"] == opened["execution_events"]
    assert load_simulation_input(frozen).execution_events[0].device_id == wind

    composed = client.post("/api/research/clusters/draft", json={
        "case_ids": ["9" * 32, peer["case_id"]], "title": "执行事件集群", "cluster_import_limit_mw": 20,
    })
    assert composed.status_code == 200, composed.body
    cluster = composed.json()
    assert [row["event_type"] for row in cluster["execution_events"]] == ["wind_drop", "random_disturbance"]
    cluster_route = f"{cases}/{'a' * 32}"
    assert client.post(cluster_route, json=cluster).status_code == 200
    options["request"]["scenario_type"] = "cluster_coordination"
    submitted = client.post(cluster_route + "/runs", json=options)
    assert submitted.status_code == 202, submitted.body
    job = submitted.json()["simulation_id"]
    frozen_cluster = client.get(f"/api/research/runs/{job}/input").json()
    assert frozen_cluster["request"]["sample_step_seconds"] == 1
    members = dict(load_simulation_input(frozen_cluster).profiles)
    assert [row.event_type for row in members["SC"].execution_events] == ["wind_drop", "random_disturbance"]
    assert not members["YA_B"].execution_events


@pytest.mark.parametrize("member_events", [1, 11])
def test_cluster_draft_inherits_member_events_and_runs_with_edited_copy(client, member_events):
    cases = "/api/research/cases"
    catalog = client.get(cases + "?cluster=false").json()["cases"]
    sources = []
    for digit, region in (("1", "SC"), ("2", "YA_B")):
        source = next(row for row in catalog if row["regions"] == [region])
        case = client.get(f"{cases}/{source['case_id']}").json()
        case["title"] = f"{region} 负荷事件样例"
        case["events"] = [
            {"event_id": f"morning-{i}", "event_type": "load_surge", "time_axis": "clock_minute",
             "target": case["network"]["members"][0], "start": 0, "end": 15, "magnitude": 1.2}
            for i in range(member_events)
        ]
        source_id = digit * 32
        saved = client.post(f"{cases}/{source_id}", json=case)
        assert saved.status_code == 200, saved.body
        sources.append(source_id)

    composed = client.post("/api/research/clusters/draft", json={
        "case_ids": sources, "title": "继承事件集群", "cluster_import_limit_mw": 20,
    })
    assert composed.status_code == 200, composed.body
    draft = composed.json()
    assert [event["target"] for event in draft["events"]] == [
        region for region in draft["network"]["members"] for _ in range(member_events)
    ]
    assert len({event["event_id"] for event in draft["events"]}) == 2 * member_events
    route = f"{cases}/{'3' * 32}"
    if 2 * member_events > 20:
        assert client.post(route, json=draft).status_code == 422
    draft["events"][0]["magnitude"] = 1.3
    draft["events"] = draft["events"][:1]
    saved = client.post(route, json=draft)
    assert saved.status_code == 200, saved.body
    started = client.post(f"{route}/runs", json={"experiment": {}, "request": {
        "scenario_type": "cluster_coordination", "region": "SC", "steps": saved.json()["intervals"],
    }})
    assert started.status_code == 202, started.body
    frozen = client.get(f"/api/research/runs/{started.json()['simulation_id']}/input").json()
    assert frozen["case"]["events"] == draft["events"]
    assert [(event["target"], event["magnitude"]) for event in frozen["request"]["events"]] == [("SC", 1.3)]
    for source_id in sources:
        original = client.get(f"{cases}/{source_id}").json()["events"]
        assert len(original) == member_events and original[0]["magnitude"] == 1.2


@pytest.mark.parametrize(("scenario", "settings"), [
    ("single_microgrid", {"regional_plan_workers": 1}),
    ("cluster_coordination", {"regional_plan_workers": 0}),
    ("cluster_coordination", {"regional_plan_workers": 4}),
    ("cluster_coordination", {"disturbance": {"load_fraction": 0.21}}),
    ("single_microgrid", {"disturbance": {"renewable_fraction": -0.01}}),
    ("single_microgrid", {"disturbance": {"seed": -1}}),
    ("single_microgrid", {"disturbance": {"correlation_seconds": 0}}),
    ("single_microgrid", {"solver": {"single_solve_seconds": [30, 60]}}),
    ("single_microgrid", {"solver": {"single_solve_seconds": [30, 60, 120, 240]}}),
    ("single_microgrid", {"solver": {"single_solve_seconds": [60, 30, 120]}}),
    ("single_microgrid", {"solver": {"single_solve_seconds": [30, 30, 120]}}),
    ("single_microgrid", {"solver": {"single_solve_seconds": [0, 60, 120]}}),
    ("single_microgrid", {"solver": {"single_solve_seconds": [30, 60, 1801]}}),
    ("single_microgrid", {"solver": {"single_solve_seconds": [True, 60, 120]}}),
    ("single_microgrid", {"solver": {"single_solve_seconds": ["30", 60, 120]}}),
    ("cluster_coordination", {"solver": {"single_solve_seconds": [30, 60, 120]}}),
])
def test_submission_rejects_invalid_model_settings(client, scenario, settings):
    response = client.post("/api/simulations", json={"scenario_type": scenario, **settings})
    assert response.status_code == 422


def test_custom_region_lifecycle_and_scenario_boundaries(client):
    area = {
        "schema_version": "custom-simulation-v2", "region_id": "TEST_D",
        "region_name": "试验区 D", "dataset_id": "TEST_D", "revision": "custom-v1",
        "synthetic": True, "start": "2026-11-24T00:00:00+08:00",
        "intervals": 4, "interval_minutes": 15, "seed": 0,
        "wind_reactive_policy": "general-333", "rolling_horizon_intervals": 4,
        "solver_seconds": 3, "pcc_min_mw": 0.01, "pcc_max_mw": 20,
        "pf_min": 0.9, "voltage_min_pu": 0.95, "voltage_max_pu": 1.05,
        "storage": {"energy_mwh": 2, "minimum_mwh": 0.1, "initial_mwh": 1,
                    "eta_charge": 0.95, "eta_discharge": 0.95},
        "loads": [], "resources": [],
        "network": {"network_id": "TEST_D", "base_mva": 10, "pcc_bus_id": "D_PCC",
                    "buses": [{"bus_id": "D_PCC", "name": "并网点", "nominal_voltage_kv": 35}],
                    "branches": [], "provenance": {"source": "synthetic test",
                    "dataset_version": "custom-v1", "synthetic": True}},
    }
    draft = {"version": "research-case-custom-v1", "title": "试验区 D",
             "regions": [area], "cluster_import_limit_mw": 20}
    publish = "/api/research/preflight?publish=true"
    missing = client.post(publish, json=draft)
    assert missing.status_code == 422
    for item in ("风机", "光伏", "储能", "SVG", "负荷"):
        assert item in missing.json()["detail"]

    net = area["network"]
    net["buses"].append({"bus_id": "D_LEAF", "name": "末端", "nominal_voltage_kv": 35})
    net["branches"].append({"branch_id": "D_LINE", "kind": "line", "from_bus_id": "D_PCC",
                            "to_bus_id": "D_LEAF", "r_pu": 0.003, "x_pu": 0.005, "s_max_mva": 5})
    for kind, bus, p, q in (("wind", "D_LEAF", 1, 0.3), ("pv", "D_PCC", 1, 0),
                            ("storage", "D_LEAF", 1, 0), ("svg", "D_LEAF", 0, 1)):
        area["resources"].append({"resource_id": kind, "kind": kind, "bus_id": bus,
                                  "p_max_mw": p, "q_max_mvar": q, "s_max_mva": 1.1,
                                  "capacity_provenance": "synthetic test"})
    area["loads"].append({"bus_id": "D_LEAF", "peak_mw": 2, "power_factor": 0.98})
    draft["curves"] = [{**csv_curve("load_p", "D_LEAF", [1000] * 4), "region": "TEST_D"}]
    view = client.post(publish, json=draft)
    assert view.status_code == 200, view.body
    revision = view.json()["revision"]
    assert view.json()["regions"][0]["series"]["load_p"]["D_LEAF"] == [1.0] * 4
    exported = client.get("/api/research/versions/" + revision).json()
    assert exported["regions"][0]["region_name"] == "试验区 D"
    assert client.post(publish, json=exported).json()["revision"] == revision
    assert client.post(publish, json={**draft, "template_sha256": "0" * 64}).status_code == 422
    for region_id in ("SC", "YA_B", "YA_C", "invalid id"):
        reserved = {**draft, "regions": [{**area, "region_id": region_id}], "curves": []}
        assert client.post(publish, json=reserved).status_code == 422
    assert client.post(publish, json={**draft, "version": "research-case-v1",
                                      "template_sha256": "0" * 64}).status_code == 422
    assert client.post(publish, json={**draft, "regions": [area, area]}).status_code == 422
    event = {"event_id": "d", "target": "TEST_D", "event_type": "load_surge",
             "time_axis": "clock_minute", "start": 0, "end": 15, "magnitude": 1.1}
    request = {"steps": 4, "region": "TEST_D", "events": [event]}
    submission = {"revision": revision, "experiment": {}, "request": request}
    assert client.post("/api/simulations", json=request).status_code == 422
    for change in ({"region": "SC"}, {"scenario_type": "cluster_coordination"},
                   {"scenario_type": "communication_fault"}, {"events": [{**event, "target": "SC"}]}):
        assert client.post("/api/research/runs", json={
            **submission, "request": {**request, **change}
        }).status_code == 422
    job = client.post("/api/research/runs", json=submission)
    assert job.status_code == 202, job.body
    job_id = job.json()["simulation_id"]
    record = client.get(f"/api/research/runs/{job_id}/input").json()
    assert record["request"]["events"][0]["target"] == "TEST_D"
    assert load_frozen_input(record).microgrids[0].name == "TEST_D"
    assert sha256(record["case_source_json"].encode()).hexdigest() == revision
    derived = client.post("/api/research/runs", json={**submission, "parent_run_id": job_id})
    assert derived.status_code == 202, derived.body


def test_coded_historical_version_preserves_source_and_operating_point(tmp_path):
    case = template("SC", True)
    source_digest, source = freeze(case)
    archive = tmp_path / (source_digest + ".json")
    archive.write_bytes(source)

    class History:
        def cluster_fleet_record(self, job_id):
            return None

        def fleet_record(self, job_id):
            return None

        def research_record(self, job_id):
            return {"case": case.model_dump(mode="json"), "revision": source_digest}

    service = ResearchLab(tmp_path, History())
    record = service.record("historical")
    digest = record["revision"]
    assert digest != source_digest
    assert archive.read_bytes() == source
    assert sha256(record["case_source_json"].encode()).hexdigest() == digest
    assert service.result_revision("historical", source_digest) == {source_digest: digest}
    coded_case = service.load(digest)
    before = inspect_case(compile_case(case), 0)
    after = inspect_case(compile_case(coded_case), 0)
    assert public_record(before) == public_record(after)


def test_edited_grid_curve_integral_and_frozen_job(client):
    draft = client.get("/api/research/template").json()
    spec = draft["regions"][0]
    network = spec["network"]
    leaf = "SC_EXPERIMENT"
    network["buses"].append(
        {"bus_id": leaf, "name": "研发支线", "nominal_voltage_kv": 35}
    )
    parent = network["branches"][0]["to_bus_id"]
    network["branches"].append(
        {
            "branch_id": "RESEARCH_LINE",
            "from_bus_id": parent,
            "to_bus_id": leaf,
            "kind": "line",
            "r_pu": 0.01,
            "x_pu": 0.02,
            "s_max_mva": 2,
        }
    )
    spec["resources"].append(
        {
            "kind": "pv",
            "bus_id": leaf,
            "resource_id": "EXP_PV",
            "p_max_mw": 1,
            "s_max_mva": 1.1,
            "q_max_mvar": 0,
        }
    )
    spec["loads"].append({"bus_id": leaf, "peak_mw": 0.8, "power_factor": 0.95})
    wind = next(r for r in spec["resources"] if r["kind"] == "wind")
    draft["curves"] = [
        csv_curve("load_p", leaf, [100, 200, 300, 400]),
        csv_curve("load_q", leaf, [10, 20, 30, 40], "kvar"),
        csv_curve("wind_available", wind["resource_id"], [0, 10, 0, 10]),
        csv_curve("pv_available", "EXP_PV", [0, 20, 40, 0]),
    ]

    def publish():
        resp = client.post("/api/research/preflight?publish=true&period=2", json=draft)
        assert resp.status_code == 200, resp.body
        return resp.json()

    with ThreadPoolExecutor(2) as pool:
        views = list(pool.map(lambda _: publish(), range(2)))
    assert views[0] == views[1]
    original = views[0]["revision"]
    preview = views[0]["regions"][0]
    assert preview["converged"] and preview["loading_pu"]["RESEARCH_LINE"] > 0
    assert preview["series"]["load_q"][leaf][2] == pytest.approx(0.03)
    assert sum(preview["series"]["load_p"][leaf]) * 0.25 == pytest.approx(0.25)
    assert preview["series"]["pv_available"][leaf][2] == pytest.approx(0.04)
    assert preview["series"]["wind_available"][wind["bus_id"]][1] == pytest.approx(0.01)
    response = client.post(
        "/api/research/runs",
        json={
            "revision": original,
            "experiment": {},
            "request": {"steps": 4},
        },
    )
    assert response.status_code == 202, response.body
    job = response.json()["simulation_id"]
    saved = client.get(f"/api/research/runs/{job}/input").json()
    physical = load_frozen_input(saved)
    assert "pyscipopt" in saved["runtime_versions"]
    assert sha256(saved["case_source_json"].encode()).hexdigest() == original
    with pytest.raises(ValueError, match="数值运行环境"):
        load_frozen_input({**saved, "runtime_versions": {"python": "different"}})
    assert physical.dataset_sha256 == original
    assert physical.profile_start.isoformat() == spec["start"]
    assert saved["curve_sha256"] == [
        sha256(c["csv"].encode()).hexdigest() for c in draft["curves"]
    ]
    assert any(
        j["simulation_id"] == job for j in client.get("/api/research/runs").json()
    )
    mg = physical.microgrids[0]
    assert list(mg.load_p_mw[leaf]) == pytest.approx([0.1, 0.2, 0.3, 0.4])
    assert any(
        r.resource_id == "EXP_PV" and r.bus_id == leaf for r in mg.resource_identities
    )
    network["branches"][-1]["from_bus_id"] = network["pcc_bus_id"]
    spec["resources"][-1]["bus_id"] = "SC_SVG"
    spec["loads"].pop()
    draft["curves"] = draft["curves"][2:]
    revised = publish()
    assert revised["revision"] != original
    assert revised["regions"][0]["series"]["load_p"][leaf] == [0] * 4
    assert revised["regions"][0]["series"]["pv_available"]["SC_SVG"][
        2
    ] == pytest.approx(0.04)
    assert revised["regions"][0]["voltage_pu"][leaf] != preview["voltage_pu"][leaf]
    assert (
        client.get(f"/api/research/versions/{original}").json()["regions"][0]["loads"][
            -1
        ]["bus_id"]
        == leaf
    )
    assert (
        client.post(f"/api/simulations/{job}/cancel", json={}).json()["state"]
        == "cancelled"
    )


@pytest.mark.parametrize(
    "problem",
    [
        "cycle",
        "duplicate_time",
        "unit",
        "orphan",
        "second_storage",
        "missing",
        "oversize",
    ],
)
def test_invalid_drafts_leave_published_version_intact(client, problem):
    draft = client.get("/api/research/template").json()
    original = client.post("/api/research/preflight?publish=true", json=draft).json()[
        "revision"
    ]
    r = draft["regions"][0]
    c = csv_curve("load_p", r["loads"][0]["bus_id"], [100] * 4)
    draft["curves"] = [c]
    if problem == "cycle":
        b = r["network"]["branches"][0]
        r["network"]["branches"].append({**b, "branch_id": "LOOP"})
    elif problem == "duplicate_time":
        c["csv"] = c["csv"].replace("15,", "0,")
    elif problem == "unit":
        c["unit"] = "kvar"
    elif problem == "orphan":
        c["target"] = "DELETED"
    elif problem == "second_storage":
        r["resources"].append(
            {
                **next(v for v in r["resources"] if v["kind"] == "storage"),
                "resource_id": "other",
            }
        )
    elif problem == "missing":
        c["csv"] = "minute,value\n0,100"
    else:
        c["csv"] = "0" * (2 * 1024 * 1024)
    resp = client.post("/api/research/preflight?publish=true", json=draft)
    assert resp.status_code == (413 if problem == "oversize" else 422), resp.body
    assert client.get("/api/research/versions/" + original).status_code == 200


def test_cluster_templates_and_clock_window(client):
    single_versions = client.get("/api/research/versions").json()["versions"]
    cluster_versions = client.get("/api/research/versions?cluster=true").json()["versions"]
    draft = client.get("/api/research/template?cluster=true").json()
    for r in draft["regions"]:
        r["start"] = "2026-09-01T09:00:00+08:00"
    response = client.post("/api/research/preflight?publish=true", json=draft)
    assert response.status_code == 200, response.body
    view = response.json()
    assert {r["region"] for r in view["regions"]} == {"SC", "YA_B", "YA_C"}
    assert client.get("/api/research/versions").json()["versions"] == single_versions
    published = client.get("/api/research/versions?cluster=true").json()["versions"]
    assert [v for v in published if v["revision"] != view["revision"]] == cluster_versions
    assert [v for v in published if v["revision"] == view["revision"]] == [{
        "revision": view["revision"],
        "title": draft["title"],
        "regions": ["SC", "YA_B", "YA_C"],
        "start": "2026-09-01T09:00:00+08:00",
        "intervals": 4,
        "interval_minutes": 15,
    }]
    event = {
        "event_id": "step",
        "event_type": "load_surge",
        "time_axis": "clock_minute",
        "target": "SC",
        "magnitude": 1.1,
        "start": 0,
        "end": 15,
    }
    job = {
        "revision": view["revision"],
        "experiment": {},
        "request": {
            "scenario_type": "cluster_coordination",
            "steps": 4,
            "events": [event],
        },
    }
    assert client.post("/api/research/runs", json=job).status_code == 422
    event.update(start=540, end=555)
    assert client.post("/api/research/runs", json=job).status_code == 202
    job["request"]["scenario_type"] = "communication_fault"
    rejection = client.post("/api/research/runs", json=job)
    assert rejection.status_code == 422
    assert "scenario_type" in rejection.json()["detail"]


def test_full_day_cases_use_the_shared_catalog_and_run_path_after_restart(tmp_path):
    root = tmp_path / "jobs"
    store = root / "research-versions"
    launcher = fixture_launcher(tmp_path / "blocked")
    cases = {
        "/api/research/versions": ("single_microgrid", {("SC",), ("YA_B",), ("YA_C",)}),
        "/api/research/versions?cluster=true": (
            "cluster_coordination", {("SC", "YA_B", "YA_C")},
        ),
    }
    with running_client(create_app(root=root, worker_launcher=launcher)) as client:
        catalog = {url: client.get(url).json()["versions"] for url in cases}
        for cluster in (False, True):
            scenario = "cluster_coordination" if cluster else "single_microgrid"
            rows = client.get(f"/api/research/cases?cluster={str(cluster).lower()}").json()["cases"]
            assert len(rows) == (1 if cluster else 3)
            for row in rows:
                case_id = row["case_id"]
                source = client.get(f"/api/research/cases/{case_id}").json()
                assert source["version"] == "research-network-v1"
                response = client.post(f"/api/research/cases/{case_id}/runs", json={
                    "request": {"scenario_type": scenario, "region": row["regions"][0], "steps": 96},
                    "expected_revision": row["input_sha256"],
                })
                assert response.status_code == 202, response.body
                job = response.json()["simulation_id"]
                frozen = client.get(f"/api/research/runs/{job}/input").json()
                profile = load_simulation_input(frozen)
                assert frozen["revision"] == row["input_sha256"]
                if cluster:
                    assert isinstance(profile, ClusterFleetProfile)
                    profiles = profile.profiles
                else:
                    assert isinstance(profile, FleetProfile)
                    profiles = ((row["regions"][0], profile),)
                assert [name for name, _ in profiles] == row["regions"]
                assert all((item.study.periods, item.study.step_minutes, item.study.start.hour,
                            item.study.rolling_horizon_intervals) == (96, 15, 0, 16)
                           for _, item in profiles)
                original = client.get("/api/research/versions/" + source["source_recipe_sha256"]).json()
                for (_, item), original_region in zip(profiles, original["regions"], strict=True):
                    modeled = {device.id: device for device in item.region.resources}
                    for device in original_region["resources"]:
                        kept = modeled[device["resource_id"]]
                        assert kept.node == device["bus_id"] and kept.kind == device["kind"]
                        if kept.kind == "svg":
                            assert kept.capacity == device["q_max_mvar"]
                        else:
                            assert kept.capacity == device["p_max_mw"] * (1000 if kept.kind == "pv" else 1)
                client.post(f"/api/simulations/{job}/cancel", json={})
        for url, (scenario, rosters) in cases.items():
            assert {tuple(entry["regions"]) for entry in catalog[url]} == rosters
            for entry in catalog[url]:
                revision = entry["revision"]
                assert (entry["intervals"], entry["interval_minutes"]) == (96, 15)
                response = client.post("/api/research/runs", json={
                    "revision": revision,
                    "request": {"scenario_type": scenario, "region": entry["regions"][0], "steps": 96},
                })
                assert response.status_code == 202, response.body
                job = response.json()["simulation_id"]
                saved = client.get(f"/api/research/runs/{job}/input").json()
                physical = load_frozen_input(saved)
                assert physical.dataset_sha256 == revision
                assert [grid.name for grid in physical.microgrids] == entry["regions"]
                assert (physical.profile_start.hour, physical.profile_start.minute) == (0, 0)
                assert list(physical.time_hours) == [step / 4 for step in range(96)]
                assert saved["request"]["steps"] == 96
                cancelled = client.post(f"/api/simulations/{job}/cancel", json={})
                assert cancelled.json()["state"] == "cancelled"

        draft = client.get("/api/research/template").json()
        authored = client.post("/api/research/preflight?publish=true", json=draft).json()["revision"]
        versions = client.get("/api/research/versions").json()["versions"]
        assert {entry["revision"] for entry in versions} == {
            authored, *(entry["revision"] for entry in catalog["/api/research/versions"]),
        }
        catalog["/api/research/versions"] = versions

    published = {file.name: file.stat().st_mtime_ns for file in store.glob("*.json")}
    with running_client(create_app(root=root, worker_launcher=launcher)) as client:
        assert {url: client.get(url).json()["versions"] for url in cases} == catalog
        assert client.get(f"/api/research/versions/{authored}").json() == draft
    assert {file.name: file.stat().st_mtime_ns for file in store.glob("*.json")} == published


def test_disabled_resource_changes_effective_set_and_external_target(client):
    draft = client.get("/api/research/template").json()
    removed = next(r for r in draft["regions"][0]["resources"] if r["kind"] == "pv")
    draft["disabled_resources"] = [removed["resource_id"]]
    response = client.post("/api/research/preflight?publish=true", json=draft)
    assert response.status_code == 200, response.body
    preview = response.json()
    assert removed["bus_id"] not in preview["regions"][0]["series"]["pv_available"]
    assert removed["resource_id"] not in [
        x["id"] for x in preview["regions"][0]["resources"]
    ]
    job = {
        "revision": preview["revision"],
        "experiment": {},
        "request": {"steps": 4, "disturbance": {
            "load_fraction": 0.08, "renewable_fraction": 0.15,
            "correlation_seconds": 17, "seed": 714,
        }},
        "pcc_target": [2.0, 0.5],
    }
    submitted = client.post("/api/research/runs", json=job)
    assert submitted.status_code == 202, submitted.body
    record = client.get(
        "/api/research/runs/" + submitted.json()["simulation_id"] + "/input"
    ).json()
    boundary = record["request"]["single_boundary"]
    assert boundary["target_p_mw"] == 2 and boundary["target_q_mvar"] == 0.5
    series = preview["regions"][0]["series"]["load_p"]
    load = next(b for b in boundary["loads"] if min(series[b["bus"]]) > 0)
    assert record["request"]["disturbance"] == job["request"]["disturbance"]
    assert load["p_mw"]["low"] == pytest.approx(0.92 * min(series[load["bus"]]))
    assert load["p_mw"]["high"] == pytest.approx(1.08 * max(series[load["bus"]]))
    resources = {r["resource_id"]: r for r in draft["regions"][0]["resources"]}
    for entry in boundary["generation"]:
        r = resources[entry["resource_id"]]
        available = preview["regions"][0]["series"][r["kind"] + "_available"][r["bus_id"]]
        assert entry["minimum_available_mw"] == pytest.approx(0.85 * min(available))
    assert removed["resource_id"] not in [
        r["resource_id"] for r in boundary["generation"]
    ]
    assert {load["bus"] for load in boundary["loads"]} == set(
        preview["regions"][0]["buses"]
    )


def test_browser_network_numbers_and_historical_revisions_round_trip(client):
    draft = client.get("/api/research/template").json()
    network = draft["regions"][0]["network"]
    network["base_mva"] = float(network["base_mva"])
    model = ResearchCase.model_validate_json(json.dumps(draft))
    old_digest, _ = freeze(model, legacy_network_numbers=True)
    digest = client.post("/api/research/preflight?publish=true", json=draft).json()[
        "revision"
    ]
    assert old_digest != digest
    network["base_mva"] = int(network["base_mva"])
    assert (
        client.post("/api/research/preflight", json=draft).json()["revision"] == digest
    )
    data = {
        "revision": digest,
        "request": {"steps": 4},
        "experiment": {},
    }
    job = client.post("/api/research/runs", json=data).json()["simulation_id"]
    saved = client.get(f"/api/research/runs/{job}/input").json()
    historical = {
        **saved,
        "revision": old_digest,
        "case": model.model_dump(mode="json"),
    }
    assert load_frozen_input(historical).dataset_sha256 == old_digest


def test_independent_cases_copy_names_and_pinned_runs(client):
    path = "/api/research/cases"
    defaults = client.get(path + "?cluster=false").json()["cases"]
    source = next(row for row in defaults if row["regions"] == ["SC"])
    original = client.get(path + "/" + source["case_id"]).json()
    name = client.get(path + "/copy-name?" + urlencode({"title": source["title"]})).json()["title"]
    assert name == source["title"] + "（副本）"
    draft = {**original, "title": name}
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda key: client.post(path + "/" + key, json=draft), ["1"*32, "2"*32]))
    assert all(r.status_code == 200 for r in replies)
    first, second = (r.json() for r in replies)
    assert {first["title"], second["title"]} == {name, source["title"] + "（副本 2）"}
    assert first["input_sha256"] != second["input_sha256"]
    assert first == client.post(path + "/" + first["case_id"], json=draft).json()
    assert client.post(path + "/" + first["case_id"], json={**draft, "title": "another"}).status_code == 422
    assert client.get(path + "/" + source["case_id"]).json() == original
    assert client.get("/api/research/versions/" + first["input_sha256"]).json()["title"] == first["title"]
    assert client.get(path + "/" + second["case_id"]).json()["title"] == second["title"]
    options = {"experiment": {},
               "request": {"region": "SC", "steps": first["intervals"]}}
    for selected in (source, first):
        response = client.post(path + "/" + selected["case_id"] + "/runs", json=options)
        assert response.status_code == 202, response.body
        record = client.get("/api/research/runs/" + response.json()["simulation_id"] + "/input").json()
        assert (record["case_id"], record["case"]["title"]) == (selected["case_id"], selected["title"])
        assert record["research_version"] == 3
        physical = load_simulation_input(record)
        assert isinstance(physical, FleetProfile) and physical.study.periods == selected["intervals"]
        revision, _ = freeze_network(NetworkResearchCase.model_validate(record["case"]))
        assert revision == record["revision"]
        assert sha256(record["profile_json"].encode()).hexdigest() == record["profile_sha256"]
    partner = next(c for c in defaults if c["regions"] == ["YA_B"])
    compose = {"revisions": [source["input_sha256"], partner["input_sha256"]],
               "title": "组合检验", "cluster_import_limit_mw": 20}
    selection = {"case_ids": [first["case_id"], partner["case_id"]], "title": "新集群", "cluster_import_limit_mw": 20}
    composed = client.post("/api/research/clusters/draft", json=selection)
    assert composed.json()["member_sources"][0]["input_sha256"] == first["input_sha256"]
    for key, member in (("3"*32, source), ("4"*32, first)):
        compose["revisions"][0] = member["input_sha256"]
        entry = client.post("/api/research/clusters/cases/" + key, json=compose)
        assert entry.status_code == 200, entry.body
    for key, member in (("3"*32, source), ("4"*32, first)):
        cluster = client.get(path + "/" + key).json()
        assert cluster["member_sources"][0]["case_id"] == member["input_sha256"]
        response = client.post(path + "/" + key + "/runs", json={
            "experiment": {}, "request": {"region": "SC", "steps": 96, "scenario_type": "cluster_coordination"},
        })
        assert response.status_code == 202, response.body
        frozen = client.get("/api/research/runs/" + response.json()["simulation_id"] + "/input").json()
        physical = load_simulation_input(frozen)
        assert isinstance(physical, ClusterFleetProfile)
        assert [region for region, _ in physical.profiles] == ["SC", "YA_B"]


def test_update_keeps_default_identity_history_and_pinned_cluster(client, tmp_path):
    root = "/api/research/cases"
    rows = client.get(root + "?cluster=false").json()["cases"]
    source = next(row for row in rows if row["regions"] == ["SC"])
    partner = next(row for row in rows if row["regions"] == ["YA_B"])
    source_path = f"{root}/{source['case_id']}"
    original = client.get(source_path + "/draft").json()
    assert original["input_sha256"] == source["input_sha256"]
    old_revision = original["input_sha256"]
    old_case = original["case"]
    partner_case = client.get(f"{root}/{partner['case_id']}").json()
    partner_case["network"]["sources"] = old_case["network"]["sources"]
    partner_case["title"] = "固定成员伙伴"
    saved_partner = client.post(f"{root}/{'b' * 32}", json=partner_case)
    assert saved_partner.status_code == 200, saved_partner.body
    partner = saved_partner.json()

    run_input = {"request": {"region": "SC", "steps": source["intervals"]}}
    old_job = client.post(source_path + "/runs", json=run_input).json()["simulation_id"]
    compose = client.post("/api/research/clusters/draft", json={
        "case_ids": [source["case_id"], partner["case_id"]],
        "title": "固定成员验证",
        "cluster_import_limit_mw": 20,
    }).json()
    legacy_cluster = {
        **compose, "region_profiles": {}, "member_sources": [],
        "member_cases": [
            {field: row[field] for field in ("case_id", "input_sha256")}
            for row in (source, partner)
        ],
    }
    cluster = f"{root}/{'c' * 32}"
    saved_cluster = client.post(cluster, json=legacy_cluster)
    assert saved_cluster.status_code == 200, saved_cluster.body

    url = source_path + "?expected_revision=" + old_revision
    invalid = {**old_case, "fleet_profile": {**old_case["fleet_profile"], "pcc_max_mw": -1}}
    assert client.put(url, json=invalid).status_code == 422
    assert client.get(source_path + "/draft").json() == original

    def payload(delta):
        profile = old_case["fleet_profile"]
        return {**old_case, "fleet_profile": {
            **profile, "purchase_price": [profile["purchase_price"][0] + delta, *profile["purchase_price"][1:]],
        }}

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda delta: client.put(url, json=payload(delta)), [10, 20]))
    assert sorted(res.status_code for res in replies) == [200, 409]
    updated = next(res.json() for res in replies if res.status_code == 200)
    assert updated["input_sha256"] != old_revision
    assert client.put(url, json=updated["case"]).json() == updated
    assert client.get(source_path + "/draft?revision=" + old_revision).json() == original
    archived = client.get("/api/research/versions/" + old_revision).json()
    frozen = NetworkResearchCase.model_validate(archived)
    assert freeze_network(frozen)[0] == old_revision
    assert editor_energy_events(frozen).model_dump(mode="json") == old_case
    assert client.get("/api/research/runs/" + old_job + "/input").json()["revision"] == old_revision

    # Default publication on service startup must leave the new catalog version in place.
    lab = ResearchLab(tmp_path / "jobs" / "research-versions", None)
    lab.publish_default_cases()
    actual = client.get(source_path + "/draft").json()
    assert actual == updated
    assert {row["case_id"]: row for row in client.get(root + "?cluster=false").json()["cases"]}[
        source["case_id"]
    ]["input_sha256"] == updated["input_sha256"]

    new_job = client.post(source_path + "/runs", json=run_input).json()["simulation_id"]
    assert client.get("/api/research/runs/" + new_job + "/input").json()["revision"] == updated["input_sha256"]
    cluster_options = {"request": {"region": "SC", "steps": 96, "scenario_type": "cluster_coordination"}}
    old_cluster_run = client.post(cluster + "/runs", json=cluster_options)
    assert old_cluster_run.status_code == 202, old_cluster_run.body
    old_cluster_job = old_cluster_run.json()["simulation_id"]
    old_cluster_record = client.get("/api/research/runs/" + old_cluster_job + "/input").json()
    assert old_cluster_record["member_inputs"][0] == archived

    cluster_revision = client.get(cluster + "/draft").json()
    cluster_case = cluster_revision["case"]
    assert cluster_case["member_sources"][0]["input_sha256"] == old_revision
    assert cluster_case["region_profiles"]["SC"] == old_case["fleet_profile"]
    cluster_case["cluster_limits"]["import_limit_mw"] = 21
    changed_cluster = client.put(
        cluster + "?expected_revision=" + cluster_revision["input_sha256"], json=cluster_case,
    )
    assert changed_cluster.status_code == 200, changed_cluster.body
    cluster_response = client.post(cluster + "/runs", json=cluster_options)
    assert cluster_response.status_code == 202, cluster_response.body
    job = cluster_response.json()["simulation_id"]
    record = client.get("/api/research/runs/" + job + "/input").json()
    assert record["case"]["region_profiles"]["SC"] == old_case["fleet_profile"]
    assert record["case"]["cluster_limits"]["import_limit_mw"] == 21


def test_digest_only_case_can_publish_a_successor_without_changing_legacy_recipe(client):
    raw = template("SC", False).model_copy(update={"title": "历史草稿"}).model_dump(mode="json")
    published = client.post("/api/research/preflight?publish=true", json=raw)
    assert published.status_code == 200, published.body
    key = published.json()["revision"]
    path = "/api/research/cases/" + key
    source = client.get(path + "/draft").json()
    response = client.put(
        path + "?expected_revision=" + source["input_sha256"],
        json={**source["case"], "title": "编辑后的历史算例"},
    )
    assert response.status_code == 200, response.body
    assert client.get(path).json()["title"] == "编辑后的历史算例"
    assert client.get("/api/research/versions/" + key).json()["title"] == "历史草稿"
    assert client.get(path + "/draft?revision=" + source["input_sha256"]).json() == source


def test_case_catalog_reopens_legacy_names_and_new_copies_after_restart(tmp_path):
    directory = tmp_path / "cases"
    lab = ResearchLab(directory, None)
    name = "同名研究算例"
    inputs = []
    for limit in (15, 20):
        case = template("SC", False).model_copy(update={"title": name, "cluster_import_limit_mw": limit})
        inputs.append(lab.inspect(case.model_dump_json().encode(), 0, True)["revision"])
    entry = lab.create_case("5" * 32, case.model_dump_json().encode(), False)
    reopened = ResearchLab(directory, None)
    rows = reopened.cases(False)["cases"]
    assert {c.case_id for c in rows if c.title == name} == set(inputs)
    assert [reopened.version(key)["cluster_import_limit_mw"] for key in inputs] == [15, 20]
    assert reopened.case(entry.case_id)["title"] == name + "（副本）"
    assert reopened.create_case(entry.case_id, case.model_dump_json().encode(), False) == entry
