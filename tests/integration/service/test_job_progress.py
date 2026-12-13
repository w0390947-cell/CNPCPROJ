"""Progress survives persistence; computation completion cannot publish success."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from oilfield_energy import job_worker
from oilfield_energy.entrypoints import legacy_simulation_worker
from oilfield_energy.bootstrap.adapters.inventory_fleet import InventoryBaseline, prepare_inventory_baseline
from oilfield_energy.bootstrap.adapters.single_fleet_input import FleetProfile
from oilfield_energy.job_manager import JobStatus, SimulationJobManager, progress_status, write_job_status
from oilfield_energy.live_journal import read_live
from oilfield_energy.runtime.algorithm_trace import AlgorithmTraceBatch
from oilfield_energy.service import ProgressUpdate, SimulationRequest, SimulationResult
from oilfield_energy.workflows.cluster_execution.contracts import RollingProgress
from oilfield_energy.workflows.research_case.api import RegionalOperation
from oilfield_energy.workflows.research_case.contracts import LocalOperatingRules
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkInventory
from tests.support.network_inventory import catalog


def initial():
    return JobStatus(
        simulation_id="a" * 32,
        name="progress",
        state="running",
        created_at="2026-09-25T00:00:00+00:00",
        updated_at="2026-09-25T00:00:00+00:00",
    )


def observation():
    return RollingProgress(
        current_window=2,
        completed_windows=1,
        total_windows=3,
        start_minute=15,
        end_minute=30,
        total_minutes=35,
        phase="executing",
    )


def test_restored_progress_and_old_status_preserve_their_evidence():
    status = progress_status(
        initial(),
        ProgressUpdate(
            stage="validating",
            label="executing",
            sequence=4,
            rolling=observation(),
        ),
    )
    restored = JobStatus.model_validate_json(status.model_dump_json())
    assert restored.rolling == observation()
    later = progress_status(
        restored, ProgressUpdate(stage="serializing", label="saving", sequence=5)
    )
    assert later.rolling == restored.rolling
    assert initial().rolling is None
    old = initial().model_dump(exclude={"rolling"})
    assert JobStatus.model_validate(old).rolling is None


@pytest.mark.parametrize("state", ["failed", "cancelled", "interrupted", "succeeded"])
def test_late_progress_cannot_revive_a_terminal_job(state):
    status = initial().model_copy(update={"state": state, "rolling": observation()})
    assert (
        progress_status(
            status,
            ProgressUpdate(
                stage="validating",
                label="late",
                sequence=4,
            ),
        )
        == status
    )


@pytest.mark.parametrize("save_fails", [False, True])
def test_worker_stays_in_saving_state_until_result_is_readable(
    tmp_path, monkeypatch, save_fails
):
    fixture = (
        Path(__file__).resolve().parents[3]
        / "web/frontend/tests/fixtures/synthetic-single-result.json"
    )
    result = SimulationResult.model_validate_json(fixture.read_bytes())
    # A failed engineering verdict is still a completed computation.
    result = result.model_copy(
        update={
            "executive_summary": result.executive_summary.model_copy(
                update={"overall_passed": False},
            )
        }
    )
    write_job_status(tmp_path, initial())
    (tmp_path / "request.json").write_text(
        SimulationRequest().model_dump_json(), encoding="utf-8"
    )

    def compute(_request, callback, *, live_callback=None, trace=None):
        callback(
            ProgressUpdate(
                stage="validating", label="executing", sequence=4, rolling=observation()
            )
        )
        callback(ProgressUpdate(stage="succeeded", label="计算完成", sequence=6))
        return result

    original_write = job_worker.atomic_write_json

    def write_result(path, payload):
        during = JobStatus.model_validate_json((tmp_path / "status.json").read_bytes())
        assert during.state.value == "running"
        assert during.stage == "serializing"
        assert during.stage_label == "正在保存仿真结果"
        assert not during.result_available
        assert not path.exists()
        if save_fails:
            raise OSError("injected disk failure")
        original_write(path, payload)

    monkeypatch.setattr(legacy_simulation_worker, "run_simulation", compute)
    monkeypatch.setattr(legacy_simulation_worker, "atomic_write_json", write_result)
    if save_fails:
        with pytest.raises(OSError, match="disk failure"):
            job_worker.run_session(tmp_path)
    else:
        job_worker.run_session(tmp_path)
        saved = SimulationResult.model_validate_json(
            (tmp_path / "result.json").read_bytes()
        )
        assert not saved.executive_summary.overall_passed
    terminal = JobStatus.model_validate_json((tmp_path / "status.json").read_bytes())
    assert terminal.state.value == ("failed" if save_fails else "succeeded")
    assert terminal.result_available is not save_fails
    assert terminal.rolling == observation()
    trace = AlgorithmTraceBatch.model_validate(read_live(tmp_path, channel="algorithm"))
    final_event = trace.events[-1]
    assert final_event.kind == "finish"
    assert final_event.node == "publish"
    assert final_event.outcome == ("error" if save_fails else "returned")


def test_local_operation_interruption_preserves_readable_result_and_history(tmp_path, monkeypatch):
    region = NetworkInventory.model_validate(catalog()).regions[0]
    region, study = prepare_inventory_baseline(
        region, InventoryBaseline(datetime.fromisoformat("2026-10-01T13:00:00+08:00"), periods=1)
    )
    profile = FleetProfile(study.model_copy(update={"local_rules": LocalOperatingRules()}), region, "b" * 64)
    original_minute = RegionalOperation.minute

    def fail_at_minute_three(self, minute):
        if minute == 3:
            raise ArithmeticError("injected AC failure")
        return original_minute(self, minute)

    monkeypatch.setattr(RegionalOperation, "minute", fail_at_minute_three)
    job = initial()
    session = tmp_path / job.simulation_id
    write_job_status(session, job)
    (session / "request.json").write_text(json.dumps({
        "research_version": 3, "case_id": "c" * 32, "revision": "b" * 64,
        "request": {"region": "A", "steps": 1, "sample_step_seconds": 10},
    }), encoding="utf-8")
    job_worker.run_session(session, load_research_case=lambda _: profile)

    saved = SimulationResult.model_validate_json((session / "result.json").read_bytes())
    evidence = saved.local_operation
    assert evidence.requested_minutes == 15
    assert len(evidence.regions["A"]) == 3
    assert evidence.failure == "A 第 3 分钟无法取得运行点：injected AC failure"
    safety = saved.execution_network
    assert safety.basis == "sampled_ac_points" and safety.sample_seconds == 10
    assert safety.completed_minutes == 3 and safety.requested_minutes == 15
    assert safety.missing_point_minutes == 1 and safety.first_missing_point.minute == 3
    assert safety.stop.stage == "execution" and safety.stop.at.reason == evidence.failure
    assert safety.unproven_minutes is None
    assert all(check.assessed_minutes == 3 for check in safety.checks)
    archived = SimulationResult.model_validate(saved.model_dump(exclude={"execution_network"}))
    assert archived.execution_network.basis == "archived_summary"
    assert archived.execution_network.missing_point_minutes is None
    assert archived.execution_network.checks[0].assessed_minutes == 0
    assert archived.execution_network.stop == safety.stop
    assert saved.executive_summary.headline == "现行运行未完成"
    assert saved.executive_summary.assessment_status == "not_applicable"
    assert saved.validation_items == []
    manager = SimulationJobManager(tmp_path)
    try:
        status = manager.get(job.simulation_id)
        assert status.result_available and status.local_operation_incomplete
        assert "未完成" in status.stage_label
        entry, = manager.run_history("single_microgrid")
        assert entry.local_operation_incomplete
        assert SimulationResult.model_validate_json(manager.read_result(job.simulation_id)) == saved
    finally:
        manager.close()
