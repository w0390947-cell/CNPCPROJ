"""Bounded shutdown for processes owned through an exclusive binary stdin pipe."""

import math
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping


@dataclass(frozen=True)
class WorkerLaunch:
    """Trusted composition input; the caller owns log_fd until launch returns."""

    module: str
    session: Path
    environment: Mapping[str, str]
    log_fd: int


WorkerLauncher = Callable[[WorkerLaunch], subprocess.Popen[bytes]]


def launch_worker(spec: WorkerLaunch) -> subprocess.Popen[bytes]:
    """Launch the installed module without a shell or source-path injection."""
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            spec.module,
            "--session",
            str(spec.session),
            "--managed",
        ],
        cwd=spec.session,
        env=dict(spec.environment),
        stdin=subprocess.PIPE,
        stdout=spec.log_fd,
        stderr=subprocess.STDOUT,
        text=False,
        bufsize=0,
    )


@dataclass(frozen=True)
class WorkerShutdownBudget:
    """Seconds for revocation, terminate and kill waits, in that order."""

    revoke_seconds: float = 1.0
    terminate_seconds: float = 2.0
    kill_seconds: float = 2.0

    def __post_init__(self) -> None:
        if any(
            not math.isfinite(value) or value <= 0
            for value in (
                self.revoke_seconds,
                self.terminate_seconds,
                self.kill_seconds,
            )
        ):
            raise ValueError("worker shutdown budgets must be finite and positive")


def stop_owned_worker(
    process: subprocess.Popen[bytes],
    budget: WorkerShutdownBudget = WorkerShutdownBudget(),
) -> None:
    """Revoke first, then wait, terminate and kill with explicit finite waits.

    The coordinator never writes to stdin. It must be an unbuffered binary
    pipe, so closing it cannot block while flushing buffered task data. Managed
    workers interpret EOF as ownership loss, before numerical imports begin.
    Fallback termination is for the owned process handle, not arbitrary PIDs.
    Final timeout or OS errors propagate; callers must not declare cancellation
    complete if the owned process could not be confirmed stopped.
    """
    try:
        if process.stdin is not None:
            process.stdin.close()
    finally:
        # Even a pipe-close failure must not leave the process running silently.
        try:
            process.wait(timeout=budget.revoke_seconds)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=budget.terminate_seconds)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=budget.kill_seconds)
