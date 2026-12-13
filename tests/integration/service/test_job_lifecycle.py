"""Real queue/worker recovery, isolated roots; no browser polling dependency."""

import asyncio
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.request import Request, urlopen

import pytest
import uvicorn
from websockets.sync.client import connect

from oilfield_energy.bootstrap import web_application
from oilfield_energy.job_manager import SimulationJobManager
from oilfield_energy.runtime.atomic_json import read_published_bytes
from oilfield_energy.service import SimulationRequest, SimulationResult
from oilfield_energy.runtime.worker_process import WorkerLauncher, launch_worker
from oilfield_energy.web_api import create_app
from tests.support.http_client import running_client
from tests.support.session_launcher import HISTORICAL_RESULT, fixture_launcher


def test_startup_failure_closes_acquired_job_resources(tmp_path: Path, monkeypatch):
    closed: list[str] = []

    class Manager:
        def __init__(self, *_args, **_kwargs):
            pass

        def tick(self):
            raise AssertionError("startup must not begin polling after assembly fails")

        def close(self):
            closed.append("manager")

    class Pump:
        def __init__(self, *_args):
            pass

        def close(self):
            closed.append("pump")

    def fail_assembly(*_args, **_kwargs):
        raise RuntimeError("configuration failed")

    monkeypatch.setattr(web_application, "SimulationJobManager", Manager)
    monkeypatch.setattr(web_application, "PeriodicWorker", Pump)
    monkeypatch.setattr(web_application, "create_field_initializer", fail_assembly)

    async def start_app() -> None:
        app = create_app(tmp_path)
        async with app.router.lifespan_context(app):
            pytest.fail("startup accepted invalid assembly")

    with pytest.raises(RuntimeError, match="configuration failed"):
        asyncio.run(start_app())

    assert closed == ["pump", "manager"]


def read(path: Path) -> dict:
    return json.loads(read_published_bytes(path).decode("utf-8"))


def await_file(path: Path, expected: str = "succeeded", timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            value = read(path)
            if value["state"] == expected:
                return value
            assert value["state"] not in {"failed", "cancelled"}, value
        time.sleep(0.02)
    raise AssertionError(f"deadline reading {path}")


@contextmanager
def server(
    root: Path,
    *,
    worker_launcher: WorkerLauncher = launch_worker,
):
    app = create_app(root, worker_launcher=worker_launcher)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        app.state.audit_port = sock.getsockname()[1]
        runner = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = Thread(target=lambda: runner.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not runner.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.02)

            def http(route: str, body: dict | None = None) -> dict:
                request = Request(
                    f"http://127.0.0.1:{sock.getsockname()[1]}" + route,
                    data=None if body is None else json.dumps(body).encode(),
                    headers={"Content-Type": "application/json"},
                )
                with urlopen(request, timeout=10) as response:
                    return json.load(response)

            yield http, app
        finally:
            runner.should_exit = True
            thread.join(20)
            assert not thread.is_alive()


def test_web_retires_device_demo_without_touching_existing_archive(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    legacy = tmp_path / "artifacts/system-demo-live/archived-epoch/telemetry-and-receipts.jsonl"
    legacy.parent.mkdir(parents=True)
    original = b'{"sequence":1}\n'
    legacy.write_bytes(original)
    with running_client(create_app(tmp_path / "jobs")) as client:
        assert client.get("/api/health").json()["service"] == "oilfield-energy-simulation"
        assert client.get("/api/simulations/history?scenario=single_microgrid").json() == []
        assert client.get("/api/research/cases?cluster=false").status_code == 200
        for endpoint in ("catalog", "telemetry", "availability"):
            assert client.get(f"/api/demo/{endpoint}").status_code == 404
        assert client.post("/api/demo/commands", {}).status_code == 404
        assert not any(path.startswith("/api/demo/") for path in client.get("/openapi.json").json()["paths"])
        logs = list(legacy.parent.parent.glob("*/telemetry-and-receipts.jsonl"))
        assert logs == [legacy]
        assert legacy.read_bytes() == original


def test_http_queue_completes_without_status_requests_or_subscribers(tmp_path):
    gate = tmp_path / "release"
    with server(tmp_path / "jobs", worker_launcher=fixture_launcher(gate)) as (
        http,
        _app,
    ):
        a = http("/api/simulations", {"steps": 2})
        b = http("/api/simulations", {"steps": 2})
        assert b["state"] == "queued"
        gate.touch()
        # Disk-only observation: no HTTP manager call can advance this queue.
        await_file(tmp_path / "jobs" / b["simulation_id"] / "status.json")
        assert (
            read(tmp_path / "jobs" / a["simulation_id"] / "status.json")["state"]
            == "succeeded"
        )
        result = http(f"/api/simulations/{b['simulation_id']}/result")
        assert result["metadata"]["steps"] == 2


def test_service_shutdown_cancels_active_and_pending_work_and_releases_root(tmp_path):
    root = tmp_path / "jobs"
    with server(root) as (http, app):
        a = http("/api/simulations", {"steps": 96})
        process = app.state.job_manager._active_process
        b = http("/api/simulations", {"steps": 8})
        assert b["state"] == "queued"
    assert process.poll() is not None
    for item in (a, b):
        assert (
            read(root / item["simulation_id"] / "status.json")["state"] == "cancelled"
        )
    replacement = SimulationJobManager(root)
    replacement.close()


def test_websocket_disconnect_does_not_stop_the_queue(tmp_path):
    root = tmp_path / "jobs"
    gate = tmp_path / "release"
    with server(root, worker_launcher=fixture_launcher(gate)) as (http, app):
        a = http("/api/simulations", {"steps": 2})
        b = http("/api/simulations", {"steps": 2})
        with connect(
            f"ws://127.0.0.1:{app.state.audit_port}/api/simulations/{a['simulation_id']}/stream"
        ) as ws:
            status = json.loads(ws.recv(timeout=5))
            assert status["simulation_id"] == a["simulation_id"]
            if status["state"] == "running":
                assert not status["result_available"]
        gate.touch()
        await_file(root / b["simulation_id"] / "status.json")


def test_second_coordinator_cannot_recover_a_live_owners_root(tmp_path):
    first = SimulationJobManager(tmp_path / "jobs")
    try:
        status = first.create(SimulationRequest(steps=96))
        with pytest.raises(RuntimeError, match="owned"):
            SimulationJobManager(tmp_path / "jobs")
        assert first.get(status.simulation_id).state.value == "running"
    finally:
        first.close()
    first.close()
    with pytest.raises(RuntimeError, match="closed"):
        first.create(SimulationRequest(steps=8))


def test_spawn_failure_does_not_poison_next_job(tmp_path):
    gate = tmp_path / "release"
    gate.touch()
    manager = SimulationJobManager(
        tmp_path / "jobs", worker_launcher=fixture_launcher(gate)
    )
    try:
        with patch(
            "oilfield_energy.job_manager.subprocess.Popen",
            side_effect=OSError("injected"),
        ):
            failed = manager.create(SimulationRequest(steps=2))
        assert failed.state.value == "failed"
        assert failed.error_code == "WORKER_START_FAILED"
        successful = manager.create(SimulationRequest(steps=2))
        deadline = time.monotonic() + 60
        while successful.state.value in {"running", "queued"}:
            assert time.monotonic() < deadline
            time.sleep(0.05)
            successful = manager.get(successful.simulation_id)
        assert successful.state.value == "succeeded"
    finally:
        manager.close()


def test_worker_import_failure_is_actionable_and_releases_queue(tmp_path):
    gate = tmp_path / "release"
    manager = SimulationJobManager(
        tmp_path / "jobs",
        worker_module="nonexistent_audit_worker",
        worker_launcher=fixture_launcher(gate),
    )
    try:
        failed = manager.create(SimulationRequest(steps=2))
        manager._worker_module = "oilfield_energy.job_worker"
        following = manager.create(SimulationRequest(steps=2))
        gate.touch()
        deadline = time.monotonic() + 60
        while following.state.value in {"queued", "running"}:
            assert time.monotonic() < deadline
            time.sleep(0.05)
            following = manager.get(following.simulation_id)
        assert following.state.value == "succeeded"
        failed_status = manager.get(failed.simulation_id)
        assert failed_status.error_code == "WORKER_IMPORT_FAILED"
        assert failed_status.error_message is not None
        assert "安装项目" in failed_status.error_message
    finally:
        manager.close()


def test_completed_legacy_directory_remains_readable_without_rewriting(tmp_path):
    root = tmp_path / "jobs"
    job_id = "c" * 32
    session = root / job_id
    session.mkdir(parents=True)
    # Existing directory contract: no execution manifest or attempts subdirectory.
    raw = HISTORICAL_RESULT.read_bytes()
    (session / "result.json").write_bytes(raw)
    (session / "status.json").write_text(
        json.dumps(
            {
                "simulation_id": job_id,
                "name": "Synthetic historical layout",
                "state": "succeeded",
                "result_available": True,
                "created_at": "2026-10-07T09:30:00+00:00",
                "updated_at": "2026-10-07T09:34:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    manager = SimulationJobManager(
        root, clock=lambda: datetime(2026, 10, 7, 12, tzinfo=timezone.utc)
    )
    try:
        restored = manager.read_result(job_id)
        assert restored == raw
        assert SimulationResult.model_validate_json(restored).metadata.steps == 2
        assert not (session / "attempts").exists()
        assert not (session / "execution_policy.json").exists()
    finally:
        manager.close()


def test_normal_cancellation_and_late_private_result_cannot_publish(tmp_path):
    manager = SimulationJobManager(tmp_path / "jobs")
    try:
        a = manager.create(SimulationRequest(steps=96))
        process, attempt = manager._active_process, manager._active_attempt
        b = manager.create(SimulationRequest(steps=8))
        assert manager.cancel(b.simulation_id).state.value == "cancelled"
        assert process.poll() is None
        assert manager.cancel(a.simulation_id).state.value == "cancelled"
        assert process.poll() is not None
        late = read(attempt / "status.json")
        late.update(state="succeeded", result_available=True)
        (attempt / "status.json").write_text(json.dumps(late), encoding="utf-8")
        (attempt / "result.json").write_text('{"late":true}', encoding="utf-8")
        manager.tick()
        assert manager.cancel(a.simulation_id).state.value == "cancelled"
        with pytest.raises(RuntimeError, match="not available"):
            manager.result_path(a.simulation_id)
        assert not (tmp_path / "jobs" / a.simulation_id / "result.json").exists()
    finally:
        manager.close()


@pytest.mark.skipif(
    os.name != "nt", reason="Windows process-handle recovery experiment"
)
@pytest.mark.parametrize("solving", [False, True])
def test_owner_crash_stops_real_worker_and_fences_its_attempt(tmp_path, solving):
    helper = Path(__file__).resolve().parents[2] / "support/job_process_owner.py"
    command = [sys.executable, "-I", str(helper), str(tmp_path)]
    if solving:
        command.append("--solving")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = None
    with (tmp_path / "owner.log").open("w") as log:
        owner = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    try:
        # A cold, full-day worker certifies its startup before entering SCIP.
        # The orphan shutdown deadline starts after the injected owner crash.
        deadline = time.monotonic() + (120 if solving else 30)
        while not (tmp_path / "ready.json").exists():
            assert owner.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)
        ready = read(tmp_path / "ready.json")
        handle = kernel.OpenProcess(0x100001, False, ready["worker_pid"])
        assert handle
        (tmp_path / "crash").touch()
        owner.wait(timeout=10)
        manager = SimulationJobManager(tmp_path / "jobs")
        try:
            job_id = ready["simulation_id"]
            assert manager.get(job_id).state.value == "interrupted"
            assert kernel.WaitForSingleObject(handle, 10000) == 0, (
                "orphan worker did not stop"
            )
            attempt = Path(ready["attempt"])
            late = read(attempt / "status.json")
            late.update(state="succeeded", result_available=True)
            (attempt / "status.json").write_text(json.dumps(late), encoding="utf-8")
            (attempt / "result.json").write_text('{"late":true}', encoding="utf-8")
            assert manager.cancel(job_id).state.value == "interrupted"
            manager.tick()
            assert manager.get(job_id).state.value == "interrupted"
            with pytest.raises(RuntimeError, match="not available"):
                manager.result_path(job_id)
        finally:
            manager.close()
    finally:
        if owner.poll() is None:
            owner.terminate()
            owner.wait(timeout=10)
        if handle:
            if kernel.WaitForSingleObject(handle, 0) == 258:
                kernel.TerminateProcess(handle, 1)
                kernel.WaitForSingleObject(handle, 10000)
            kernel.CloseHandle(handle)
