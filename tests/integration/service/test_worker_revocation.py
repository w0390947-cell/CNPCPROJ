"""Real owned processes: startup cancellation and queue recovery are bounded."""

import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from oilfield_energy.job_manager import SimulationJobManager
from oilfield_energy.runtime.worker_process import stop_owned_worker
from oilfield_energy.service import SimulationRequest


def _wait_ready(path: Path, process: subprocess.Popen[bytes]) -> dict:
    deadline = time.monotonic() + 10
    while not path.exists():
        assert process.poll() is None, (
            "probe exited before reaching the composition boundary"
        )
        assert time.monotonic() < deadline, "worker did not reach startup checkpoint"
        time.sleep(0.01)
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("load_sdk", [False, True])
def test_owner_revocation_stops_actual_interpreter_during_numerical_imports(
    tmp_path, load_sdk
):
    script = Path(__file__).resolve().parents[2] / "support/worker_startup_probe.py"
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    with (tmp_path / "worker.log").open("wb") as log:
        command = [sys.executable, str(script), "--session", str(tmp_path), "--managed"]
        if load_sdk:
            command.append("--probe-numerical-import")
        process = subprocess.Popen(
            command,
            cwd=tmp_path,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=log,
            text=False,
            bufsize=0,
        )
        handle = None
        try:
            ready = _wait_ready(tmp_path / "ready.json", process)
            assert "oilfield_energy.service" not in ready["loaded"]
            assert {"cvxpy", "numpy", "pyscipopt"}.issubset(ready["loaded"]) is load_sdk
            if os.name == "nt":
                # sys.executable can be the venv launcher; observe the PID
                # reported by the actual interpreter rather than only its parent.
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.OpenProcess.argtypes = [
                    ctypes.c_ulong,
                    ctypes.c_int,
                    ctypes.c_ulong,
                ]
                kernel.OpenProcess.restype = ctypes.c_void_p
                kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
                kernel.CloseHandle.argtypes = [ctypes.c_void_p]
                handle = kernel.OpenProcess(0x00100000, False, ready["pid"])
                assert handle, ctypes.get_last_error()
            stop_owned_worker(process)
            assert process.returncode == 74
            if handle:
                assert kernel.WaitForSingleObject(handle, 2000) == 0
        finally:
            if process.poll() is None:
                stop_owned_worker(process)
            if handle:
                kernel.CloseHandle(handle)


def test_failed_import_releases_queue_and_next_worker_can_be_cancelled(tmp_path):
    manager = SimulationJobManager(
        tmp_path / "jobs", worker_module="nonexistent_revocation_probe"
    )
    try:
        failed = manager.create(SimulationRequest(steps=8))
        manager._worker_module = "oilfield_energy.entrypoints.simulation_worker"
        following = manager.create(SimulationRequest(steps=96))
        deadline = time.monotonic() + 10
        while manager.get(failed.simulation_id).state.value != "failed":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert manager.get(failed.simulation_id).error_code == "WORKER_IMPORT_FAILED"
        assert manager.get(following.simulation_id).state.value == "running"
        process = manager._active_process
        assert process is not None
        started = time.monotonic()
        assert manager.cancel(following.simulation_id).state.value == "cancelled"
        assert time.monotonic() - started < 7
        assert process.poll() is not None
        with pytest.raises(RuntimeError, match="not available"):
            manager.result_path(following.simulation_id)
        assert not (manager.root / following.simulation_id / "result.json").exists()
    finally:
        manager.close()


def test_shutdown_releases_root_with_active_and_queued_work(tmp_path):
    root = tmp_path / "jobs"
    manager = SimulationJobManager(root)
    first = manager.create(SimulationRequest(steps=96))
    second = manager.create(SimulationRequest(steps=8))
    process = manager._active_process
    assert process is not None
    manager.close()
    assert process.poll() is not None
    for item in (first, second):
        assert (
            json.loads(
                (root / item.simulation_id / "status.json").read_text(encoding="utf-8")
            )["state"]
            == "cancelled"
        )
    replacement = SimulationJobManager(root)
    replacement.close()


def test_default_worker_reaches_shared_service_before_cancellation(tmp_path):
    manager = SimulationJobManager(tmp_path / "jobs")
    try:
        status = manager.create(SimulationRequest(steps=96))
        deadline = time.monotonic() + 15
        while status.stage == "worker_starting":
            assert time.monotonic() < deadline, status.model_dump_json()
            time.sleep(0.02)
            status = manager.get(status.simulation_id)
        assert status.state.value == "running", status.model_dump_json()
        assert manager.cancel(status.simulation_id).state.value == "cancelled"
    finally:
        manager.close()
