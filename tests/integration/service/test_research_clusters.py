"""Compose independently frozen members without losing local object identity."""

from copy import deepcopy
import json
from pathlib import Path

from oilfield_energy.bootstrap.adapters.research_case import load_frozen_input
from oilfield_energy.bootstrap.adapters.simulation_input import load_simulation_input
from oilfield_energy.service import _combined_topology
from oilfield_energy.workflows.research_case.api import (
    compose_case_from_versions,
    freeze,
    member_cases,
)
from oilfield_energy.workflows.research_case.contracts import (
    ClusterSelection,
    ResearchCase,
)
from oilfield_energy.web_api import create_app
from tests.support.http_client import running_client
from tests.support.session_launcher import fixture_launcher


def stationary_member(region):
    sample = (
        Path(__file__).resolve().parents[3]
        / "examples/research/stationary-cluster.json"
    )
    case = json.loads(sample.read_text(encoding="utf-8"))
    area = case["regions"][0]
    case.update(
        title=region,
        regions=[area],
        curves=[{**c, "region": region} for c in case["curves"] if c["region"] == "SC"],
    )
    if region != "SC":
        case.update(version="research-case-custom-v1", template_sha256=None)
        area.update(
            schema_version="custom-simulation-v2", region_name=region, region_id=region
        )
    return case


def test_historical_member_digest_survives_browser_number_normalization():
    from oilfield_energy.bootstrap.research_lab import ResearchLab
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as folder:
        store = ResearchLab(Path(folder), None)
        sources = [
            ResearchCase.model_validate_json(json.dumps(stationary_member(r)))
            for r in ("SC", "TEST_D")
        ]
        old, raw = freeze(sources[0], legacy_network_numbers=True)
        assert old != freeze(sources[0])[0]
        (Path(folder) / f"{old}.json").write_bytes(raw)
        second = store.inspect(sources[1].model_dump_json().encode(), 0, True)[
            "revision"
        ]
        selection = json.dumps(
            dict(
                title="historical", revisions=[old, second], cluster_import_limit_mw=50
            )
        ).encode()
        composed = store.compose(selection)
        digest, browser_file = freeze(composed)
        assert store.inspect(browser_file, 0, True)["revision"] == digest
        restored = store.load(digest)
        assert restored.members[0].revision == old
        assert (
            freeze(next(member_cases(restored)), legacy_network_numbers=True)[1] == raw
        )


def test_member_curve_limits_are_per_single_grid():
    sources = [
        ResearchCase.model_validate_json(json.dumps(stationary_member(f"AREA_{i}")))
        for i in range(24)
    ]
    revisions = tuple(freeze(s)[0] for s in sources)
    selection = ClusterSelection(
        title="large", revisions=revisions, cluster_import_limit_mw=500
    )
    combined = compose_case_from_versions(selection, sources)
    assert len(combined.curves) > 192
    assert list(member_cases(combined)) == sources


def test_frozen_two_region_case_uses_the_normal_cluster_catalog(tmp_path):
    app = create_app(root=tmp_path / "jobs", worker_launcher=fixture_launcher(tmp_path / "blocked"))
    with running_client(app) as client:
        draft = client.get("/api/research/template?cluster=true").json()
        draft["regions"] = draft["regions"][:2]
        saved = client.post("/api/research/preflight?publish=true", json=draft)
        assert saved.status_code == 200, saved.body
        revision = saved.json()["revision"]
        for catalog, expected in (
            ("/api/research/editor/versions", True),
            ("/api/research/versions?cluster=true", False),
            ("/api/research/versions?cluster=false", False),
        ):
            entries = client.get(catalog).json()["versions"]
            assert any(item["revision"] == revision for item in entries) == expected
        rows = client.get("/api/research/cases?cluster=true").json()["cases"]
        row = next(item for item in rows if item["case_id"] == revision)
        opened = client.get(f"/api/research/cases/{revision}/draft").json()
        assert set(opened["case"]["region_profiles"]) == set(row["regions"])
        run = client.post(f"/api/research/cases/{revision}/runs", {
            "expected_revision": row["input_sha256"],
            "request": {"scenario_type": "cluster_coordination", "region": row["regions"][0],
                        "steps": row["intervals"]},
        })
        assert run.status_code == 202, run.body


def test_saved_single_and_composed_cluster_use_independently_frozen_tariffs(tmp_path):
    app = create_app(
        root=tmp_path / "jobs", worker_launcher=fixture_launcher(tmp_path / "blocked")
    )

    def tariff(prices):
        return {
            "filename": "purchase-tariff.csv",
            "unit": "CNY/MWh",
            "step_minutes": 15,
            "csv": "minute,value\n"
            + "\n".join(f"{i * 15},{price}" for i, price in enumerate(prices)),
        }

    with running_client(app) as client:
        preview = client.get(
            "/api/research/tariff/default?start=2026-11-25T16:45:00%2B08:00&periods=4"
        )
        assert preview.status_code == 200 and preview.json()["price_cny_per_mwh"] == [
            720,
            1180,
            1180,
            1180,
        ]
        assert (
            client.get(
                "/api/research/tariff/default?start=2026-11-25T16:45:00&periods=4"
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/research/tariff/default?start=2026-11-25T23:45:00%2B08:00&periods=4"
            ).status_code
            == 422
        )
        single_ids = ["a" * 32, "b" * 32]
        prices = [[300, 550, 810, 1000], [400, 500, 600, 700]]
        revisions = []
        for id_, region, schedule in zip(
            single_ids, ("SC", "TEST_D"), prices, strict=True
        ):
            source = stationary_member(region)
            source["tariff"] = tariff(schedule)
            saved = client.post(f"/api/research/cases/{id_}", json=source)
            assert saved.status_code == 200, saved.body
            revisions.append(saved.json()["input_sha256"])
            reopened = client.get(f"/api/research/cases/{id_}").json()
            assert reopened["fleet_profile"]["purchase_price"] == schedule

        response = client.post(
            "/api/research/clusters/draft",
            json={
                "title": "统一电价算例",
                "cluster_import_limit_mw": 40,
                "case_ids": single_ids,
            },
        )
        assert response.status_code == 200, response.body
        cluster = response.json()
        members = cluster["network"]["members"]
        assert [cluster["region_profiles"][m]["purchase_price"] for m in members] == prices

        uniform = [700, 0, 1300, 285]
        cluster_id = "c" * 32
        compact = client.post(
            f"/api/research/clusters/cases/{cluster_id}",
            json={
                "title": cluster["title"],
                "revisions": revisions,
                "cluster_import_limit_mw": 40,
                "tariff": tariff(uniform),
            },
        )
        assert compact.status_code == 200, compact.body
        reopened_cluster = client.get(f"/api/research/cases/{cluster_id}").json()
        assert [reopened_cluster["region_profiles"][m]["purchase_price"] for m in members] == [uniform] * len(members)

        for id_, scenario, schedule in (
            (single_ids[0], "single_microgrid", prices[0]),
            (cluster_id, "cluster_coordination", uniform),
        ):
            response = client.post(
                f"/api/research/cases/{id_}/runs",
                json={
                    "experiment": {},
                    "request": {"region": "SC", "steps": 4, "scenario_type": scenario},
                },
            )
            assert response.status_code == 202, response.body
            job_id = response.json()["simulation_id"]
            frozen = client.get(f"/api/research/runs/{job_id}/input").json()
            physical = load_simulation_input(frozen)
            profiles = physical.profiles if scenario == "cluster_coordination" else (("SC", physical),)
            assert all(list(profile.study.purchase_price) == schedule for _, profile in profiles)


def test_composed_cluster_lifecycle(tmp_path):
    app = create_app(
        root=tmp_path / "jobs", worker_launcher=fixture_launcher(tmp_path / "blocked")
    )
    with running_client(app) as client:
        publish = "/api/research/preflight?publish=true"
        existing = client.get("/api/research/regions").json()["versions"]
        existing_clusters = client.get("/api/research/versions?cluster=true").json()["versions"]
        regions = ["SC", "TEST_D", "TEST_E", "TEST_F"]
        revisions = []
        for region in regions:
            single = stationary_member(region)
            if region == "TEST_D":
                single["disabled_resources"] = ["SC:wind:SC_WT2"]
                single["curves"] = [
                    c for c in single["curves"] if c["target"] != "SC:wind:SC_WT2"
                ]
            result = client.post(publish, json=single)
            assert result.status_code == 200, result.body
            revisions.append(result.json()["revision"])
        catalog = client.get("/api/research/regions").json()["versions"]
        assert {v["revision"] for v in catalog} == set(revisions) | {
            v["revision"] for v in existing
        }
        for count in (2, 3, 4):
            selection = dict(
                title="组合", revisions=revisions[:count], cluster_import_limit_mw=40
            )
            response = client.post("/api/research/clusters/compose", json=selection)
            assert response.status_code == 200, response.body
            cluster = response.json()
            assert [m["revision"] for m in cluster["members"]] == revisions[:count]
            preview = client.post(publish, json=cluster)
            assert preview.status_code == 200, preview.body
            assert [r["region"] for r in preview.json()["regions"]] == regions[:count]
            first, second = preview.json()["regions"][:2]
            assert "SC:wind:SC_WT2" in {r["id"] for r in first["resources"]}
            assert "SC:wind:SC_WT2" not in {r["id"] for r in second["resources"]}
            digest = preview.json()["revision"]
            assert (
                client.post(
                    "/api/research/clusters/preflight?publish=true", json=selection
                ).json()["revision"]
                == digest
            )
            assert client.get("/api/research/versions/" + digest).json() == cluster
        assert client.get("/api/research/regions").json()["versions"] == catalog
        assert {v["revision"] for v in client.get("/api/research/versions").json()["versions"]} == {
            v["revision"] for v in catalog
        }
        listed_clusters = client.get("/api/research/versions?cluster=true").json()["versions"]
        added_clusters = [entry for entry in listed_clusters if entry not in existing_clusters]
        assert {tuple(entry["regions"]) for entry in added_clusters} == {
            tuple(regions[:count]) for count in (2, 3, 4)
        }
        changed = deepcopy(cluster)
        changed["regions"][1]["seed"] += 1
        assert client.post(publish, json=changed).status_code == 422
        updated = stationary_member("TEST_D")
        updated["regions"][0]["seed"] += 1
        mismatch = client.post(
            publish + "&expected_revision=" + revisions[1], json=updated
        )
        assert mismatch.status_code == 422
        assert client.get("/api/research/regions").json()["versions"] == catalog
        newer = client.post(publish, json=updated).json()["revision"]
        editor = client.get("/api/research/editor/versions").json()["versions"]
        matching = [v["revision"] for v in editor if v["title"] == "TEST_D"]
        assert set(matching) == {revisions[1], newer}
        assert all(entry in editor for entry in listed_clusters)
        for revision in matching:
            reopened = client.get("/api/research/versions/" + revision).json()
            assert reopened["regions"][0]["seed"] == (
                updated["regions"][0]["seed"] if revision == newer
                else stationary_member("TEST_D")["regions"][0]["seed"]
            )
        assert newer != revisions[1]
        replacement = client.post(
            "/api/research/clusters/compose",
            json={
                **selection,
                "revisions": [revisions[0], newer],
            },
        ).json()
        assert replacement["members"][1]["revision"] == newer
        assert (
            client.get("/api/research/versions/" + digest).json()["members"][1][
                "revision"
            ]
            == revisions[1]
        )
        assert (
            client.post(
                "/api/research/clusters/compose",
                json={**selection, "revisions": [revisions[0]] * 2},
            ).status_code
            == 422
        )
        other = stationary_member("TEST_X")
        other["regions"][0]["intervals"] = 8
        other["curves"] = []
        another = client.post(publish, json=other).json()["revision"]
        incompatible = client.post(
            "/api/research/clusters/compose",
            json={**selection, "revisions": [revisions[0], another]},
        )
        assert (
            incompatible.status_code == 422
            and "intervals" in incompatible.json()["detail"]
        )
        run = {
            "revision": digest,
            "experiment": {},
            "request": {
                "region": "TEST_D",
                "scenario_type": "cluster_coordination",
                "steps": 4,
                "events": [
                    {
                        "event_id": "load",
                        "event_type": "load_surge",
                        "target": "TEST_D",
                        "time_axis": "clock_minute",
                        "start": 0,
                        "end": 15,
                        "magnitude": 1.1,
                    }
                ],
            },
        }
        for scenario in ("communication_fault", "single_microgrid"):
            assert (
                client.post(
                    "/api/research/runs",
                    json={
                        **run,
                        "request": {**run["request"], "scenario_type": scenario},
                    },
                ).status_code
                == 422
            )
        outside = deepcopy(run)
        outside["request"]["events"][0]["target"] = "OUTSIDE"
        assert client.post("/api/research/runs", json=outside).status_code == 422
        result = client.post("/api/research/runs", json=run)
        assert result.status_code == 202, result.body
        evidence = client.get(
            "/api/research/runs/" + result.json()["simulation_id"] + "/input"
        ).json()
        physical = load_frozen_input(evidence)
        assert [m.name for m in physical.microgrids] == regions
        nodes, edges = _combined_topology(physical, regions)
        node_ids = {n.id for n in nodes}
        assert len(nodes) == len(node_ids)
        assert all(e.source in node_ids and e.target in node_ids for e in edges)
        assert {n.region for n in nodes if n.kind == "pcc"} == set(regions)
        for region in regions:
            local_ids = {n.id for n in nodes if n.region == region}
            assert local_ids
            assert all(
                edge.source in local_ids and edge.target in local_ids
                for edge in edges if edge.region == region
            )
