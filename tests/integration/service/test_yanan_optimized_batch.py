"""Check that the offline batch submits and archives through the Web job service."""

import json

import pytest

from oilfield_energy.bootstrap.adapters.research_catalog import freeze_network
from oilfield_energy.bootstrap.research_lab import ResearchLab
from oilfield_energy.job_manager import SimulationJobManager, atomic_write_json
from oilfield_energy.runtime.job_budget import JobExecutionLimits
from oilfield_energy.workflows.research_case.api import editor_energy_events
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase
from tests.integration.service.test_fleet_submission import fleet_source
from tools import run_yanan_optimized_cases as batch


@pytest.fixture
def plans(monkeypatch):
    monkeypatch.setattr(batch, "PERIODS", 1)
    monkeypatch.setattr(batch, "MINUTES", 15)
    cases = []
    inputs = {}
    for code, case_id in (("a", "1" * 32), ("b", "2" * 32)):
        source = fleet_source(("pv",))
        source["title"] = f"测试区域 {code}"
        source["network"]["regions"][0]["id"] = code
        source["network"]["members"] = [code]
        source["fleet_profile"]["daily_power_factor_lines"] = [
            {"branch_id": "line", "label": "测试线路", "station_bus": "pcc"}
        ]
        case = editor_energy_events(NetworkResearchCase.model_validate(source))
        revision, inputs[case_id] = freeze_network(case)
        cases.append(dict(case_id=case_id, input_sha256=revision, region=code.upper(), title=case.title))
    return cases, inputs


def test_runs_sequentially_and_resumes_without_resubmitting(tmp_path, plans):
    cases, inputs = plans
    assert batch.run_batch(tmp_path, cases, inputs, None) == 0
    report = json.loads((tmp_path / "summary.json").read_bytes())
    archived = []
    for row in report["runs"]:
        archive = tmp_path / row["region"].lower()
        assert row["outcome"] == "complete"
        assert row["completed_minutes"] == row["metered_minutes"] == 15
        assert "line" in row["daily_power_factor"]
        assert (archive / "result.json").is_file()
        request = json.loads((archive / "request.json").read_bytes())["request"]
        assert request["sample_step_seconds"] == 1
        assert request["solver"]["single_solve_seconds"] == [180, 600, 1800]
        archived.append(json.loads((archive / "status.json").read_bytes()))
    assert archived[0]["updated_at"] <= archived[1]["created_at"]
    assert batch.run_batch(tmp_path, cases, inputs, None) == 0
    assert json.loads((tmp_path / "summary.json").read_bytes()) == report


def test_admitted_job_is_recovered_when_the_batch_wasnt_checkpointed(tmp_path, plans):
    cases, inputs = plans
    manifest = batch.load_manifest(tmp_path, cases, None)
    atomic_write_json(tmp_path / "summary.json", manifest)
    with pytest.raises(ValueError, match="配置已变化"):
        batch.load_manifest(tmp_path, cases, 12)
    jobs = SimulationJobManager(tmp_path / "web-jobs",
                                execution_limits=JobExecutionLimits(total_seconds=24 * 3600.0))
    try:
        lab = ResearchLab(tmp_path / "research-versions", jobs)
        row = manifest["runs"][0]
        lab.create_case(row["case_id"], inputs[row["case_id"]], composed=False, local_editor=True)
        accepted = lab.submit_case(row["case_id"], json.dumps(batch.submission(manifest, row)).encode(),
                                   local_editor=True)
    finally:
        jobs.close()
    assert batch.run_batch(tmp_path, cases, inputs, None) == 1
    first, second = json.loads((tmp_path / "summary.json").read_bytes())["runs"]
    assert first["simulation_id"] == accepted["simulation_id"]
    assert first["outcome"] == "cancelled"
    assert second["outcome"] == "complete"


def test_deadline_records_failure_and_moves_to_the_next_case(tmp_path, plans):
    cases, inputs = plans
    assert batch.run_batch(tmp_path, cases, inputs, 0.05 / 3600) == 1
    report = json.loads((tmp_path / "summary.json").read_bytes())
    for row in report["runs"]:
        assert row["outcome"] == "failed"
        assert row["error_code"] == "JOB_DEADLINE_EXCEEDED"
        assert not (tmp_path / row["region"].lower() / "result.json").exists()
