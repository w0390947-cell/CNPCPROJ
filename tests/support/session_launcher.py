"""Trusted launcher injection for deterministic, real-process protocol tests."""

import subprocess
import sys
from pathlib import Path

from oilfield_energy.runtime.worker_process import (
    WorkerLaunch,
    WorkerLauncher,
    launch_worker,
)

HISTORICAL_RESULT = (
    Path(__file__).resolve().parents[1] / "fixtures/jobs/historical-single-result.json"
)


def fixture_launcher(gate: Path) -> WorkerLauncher:
    script = Path(__file__).with_name("session_worker.py")

    def launch(spec: WorkerLaunch) -> subprocess.Popen[bytes]:
        if spec.module not in {
            "oilfield_energy.entrypoints.simulation_worker",
            "oilfield_energy.job_worker",
        }:
            return launch_worker(spec)
        return subprocess.Popen(
            [
                sys.executable,
                "-I",
                str(script),
                "--session",
                str(spec.session),
                "--managed",
                "--gate",
                str(gate),
                "--fixture",
                str(HISTORICAL_RESULT),
            ],
            cwd=spec.session,
            env=dict(spec.environment),
            stdin=subprocess.PIPE,
            stdout=spec.log_fd,
            stderr=subprocess.STDOUT,
            text=False,
            bufsize=0,
        )

    return launch
