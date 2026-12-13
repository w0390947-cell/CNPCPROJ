"""Real processes and publication: total budgets do not require client polling."""

import json
from threading import enumerate as active_threads
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from oilfield_energy import job_manager
from oilfield_energy.bootstrap.adapters import simulation_jobs
from oilfield_energy.job_manager import SimulationJobManager
from oilfield_energy.runtime.job_budget import (
    JobExecutionLimits,
    JobExecutionRecord,
    JobQueueCapacityError,
)
from oilfield_energy.service import SimulationRequest
from oilfield_energy.web_api import create_simulation
from tests.support.session_launcher import fixture_launcher


@pytest.fixture(autouse=True)
def deadline_threads_are_released():
    before = {
        thread.ident
        for thread in active_threads()
        if thread.name == "simulation-total-budget"
    }
    yield
    after = {
        thread.ident
        for thread in active_threads()
        if thread.name == "simulation-total-budget"
    }
    assert after == before


def test_unvalidated_config_copy_is_rejected_before_allocating_resources(tmp_path):
    root = tmp_path / "invalid-limits"
    invalid = JobExecutionLimits().model_copy(update={"total_seconds": -1})
    with pytest.raises(ValueError):
        SimulationJobManager(root, execution_limits=invalid)
    assert not root.exists()


@pytest.mark.parametrize("name", ["result.json", "live.json"])
def test_streamed_job_json_preserves_previous_file_on_encoding_failure(tmp_path, name):
    path = tmp_path / name
    payload = {"地区": "新寨", "p_mw": [1.25, 0]}
    compact = name == "result.json"
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps(payload, ensure_ascii=False, indent=None if compact else 2,
                                   separators=(",", ":") if compact else None), encoding="utf-8")
    job_manager.atomic_write_json(path, payload)
    assert path.read_bytes() == expected.read_bytes()
    with pytest.raises(ValueError):
        job_manager.atomic_write_json(path, {"valid": payload, "invalid": float("nan")})
    assert path.read_bytes() == expected.read_bytes()
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(
    "scenario, research, expected",
    [
        ("single_microgrid", None, "1"),
        ("single_microgrid", {"research_version": 2}, "1"),
        ("single_microgrid", {"case": {"fleet_profile": {"local_rules": {}}}}, None),
        ("cluster_coordination", None, None),
    ],
)
def test_worker_blas_defaults_are_scoped_to_single_optimization(tmp_path, monkeypatch, scenario, research, expected):
    monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
    monkeypatch.setenv("MKL_NUM_THREADS", "3")
    launches = []
    delegate = fixture_launcher(tmp_path / "blocked")

    def launch(spec):
        launches.append(spec.environment)
        return delegate(spec)

    manager = SimulationJobManager(tmp_path / "jobs", worker_launcher=launch)
    try:
        manager.create(SimulationRequest(scenario_type=scenario, steps=4), research=research)
        assert launches[0].get("OPENBLAS_NUM_THREADS") == expected
        assert launches[0]["MKL_NUM_THREADS"] == "3"
    finally:
        manager.close()


def test_watchdog_stops_worker_without_client_or_coordinator_polling(tmp_path):
    manager = SimulationJobManager(
        tmp_path / "jobs",
        execution_limits=JobExecutionLimits(total_seconds=1),
        worker_launcher=fixture_launcher(tmp_path / "blocked"),
    )
    try:
        status = manager.create(SimulationRequest(steps=2))
        process = manager._active_process
        assert process is not None
        # Deliberately no manager.get/tick until the OS confirms process exit.
        assert process.wait(timeout=8) != 0
        failed = manager.get(status.simulation_id)
        assert failed.state.value == "failed"
        assert failed.error_code == "JOB_DEADLINE_EXCEEDED"
        assert not failed.result_available
        assert not (manager.root / status.simulation_id / "result.json").exists()
        record = JobExecutionRecord.model_validate_json(
            (manager.root / status.simulation_id / "execution_policy.json").read_bytes()
        )
        assert record.limits.total_seconds == 1
    finally:
        manager.close()


def test_expired_queue_entries_never_launch_or_reset_budget(tmp_path):
    clock = [0.0]
    launches = []
    delegate = fixture_launcher(tmp_path / "blocked")

    def launch(spec):
        launches.append(spec)
        return delegate(spec)

    manager = SimulationJobManager(
        tmp_path / "jobs",
        monotonic_clock=lambda: clock[0],
        execution_limits=JobExecutionLimits(total_seconds=10),
        worker_launcher=launch,
    )
    try:
        first = manager.create(SimulationRequest(steps=96))
        second = manager.create(SimulationRequest(steps=2))
        assert second.state.value == "queued"
        clock[0] = 10
        assert manager.get(second.simulation_id).error_code == "JOB_DEADLINE_EXCEEDED"
        assert manager.get(first.simulation_id).error_code == "JOB_DEADLINE_EXCEEDED"
        assert len(launches) == 1
        assert not (manager.root / second.simulation_id / "attempts").exists()
    finally:
        manager.close()


def test_queued_time_is_deducted_from_the_next_workers_budget(tmp_path):
    clock = [0.0]
    wall = datetime(2026, 11, 8, tzinfo=timezone.utc)
    manager = SimulationJobManager(
        tmp_path / "jobs",
        monotonic_clock=lambda: clock[0],
        clock=lambda: wall + timedelta(seconds=clock[0]),
        execution_limits=JobExecutionLimits(total_seconds=10),
        worker_launcher=fixture_launcher(tmp_path / "blocked"),
    )
    try:
        manager.create(SimulationRequest(steps=96))
        clock[0] = 4
        second = manager.create(SimulationRequest(steps=2))
        record_path = manager.root / second.simulation_id / "execution_policy.json"
        original = record_path.read_bytes()
        clock[0] = 10
        assert manager.get(second.simulation_id).state.value == "running"
        assert manager._deadlines[second.simulation_id] == 14
        clock[0] = 14
        assert manager.get(second.simulation_id).error_code == "JOB_DEADLINE_EXCEEDED"
        assert record_path.read_bytes() == original
    finally:
        manager.close()


@pytest.mark.parametrize("expire_during_publication", [False, True])
def test_private_success_cannot_publish_after_total_budget(
    tmp_path, monkeypatch, expire_during_publication
):
    clock = [0.0]
    gate = tmp_path / "release"
    gate.touch()
    manager = SimulationJobManager(
        tmp_path / "jobs",
        monotonic_clock=lambda: clock[0],
        execution_limits=JobExecutionLimits(total_seconds=10),
        worker_launcher=fixture_launcher(gate),
    )
    try:
        status = manager.create(SimulationRequest(steps=2))
        process, attempt = manager._active_process, manager._active_attempt
        assert process is not None and attempt is not None
        assert process.wait(timeout=20) == 0
        assert (
            json.loads((attempt / "status.json").read_bytes())["state"] == "succeeded"
        )
        if expire_during_publication:
            original_write = simulation_jobs.atomic_write_json

            def write(path, value):
                original_write(path, value)
                if path == manager.root / status.simulation_id / "result.json":
                    clock[0] = 10

            monkeypatch.setattr(simulation_jobs, "atomic_write_json", write)
        else:
            clock[0] = 10
        failed = manager.get(status.simulation_id)
        assert failed.state.value == "failed" and not failed.result_available
        assert failed.error_code == "JOB_DEADLINE_EXCEEDED"
        with pytest.raises(RuntimeError, match="not available"):
            manager.read_result(status.simulation_id)
    finally:
        manager.close()


def test_queue_capacity_rejects_before_directory_creation_and_maps_to_429(tmp_path):
    manager = SimulationJobManager(
        tmp_path / "jobs",
        execution_limits=JobExecutionLimits(max_queued_jobs=1),
        worker_launcher=fixture_launcher(tmp_path / "blocked"),
    )
    try:
        manager.create(SimulationRequest(steps=96))
        manager.create(SimulationRequest(steps=96))
        directories = {path.name for path in manager.root.iterdir()}
        with pytest.raises(JobQueueCapacityError):
            manager.create(SimulationRequest(steps=2))
        with pytest.raises(HTTPException) as caught:
            create_simulation(SimulationRequest(steps=2), manager)
        assert caught.value.status_code == 429
        assert {path.name for path in manager.root.iterdir()} == directories
    finally:
        manager.close()
