"""An independently watched process deadline with one completion decision."""

import math
import subprocess
import time
from threading import Event, Lock, Thread, current_thread
from typing import Callable

from .worker_process import WorkerShutdownBudget, stop_owned_worker


class WorkerDeadline:
    """Own the watchdog lifecycle, independently of HTTP or coordinator polling.

    A deadline wins unless completion is claimed before it. Claim only after
    validating and preparing all result documents. The final atomic status
    commit follows that decision; filesystem latency is not a hard-real-time
    guarantee. Native termination failures remain observable and propagate on
    stop; callers must not report a confirmed stop on failure.
    """

    def __init__(
        self,
        process: subprocess.Popen[bytes],
        deadline: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        interval_seconds: float = 0.05,
        shutdown: WorkerShutdownBudget = WorkerShutdownBudget(),
    ) -> None:
        if (
            not math.isfinite(deadline)
            or not math.isfinite(interval_seconds)
            or interval_seconds <= 0
        ):
            raise ValueError(
                "worker deadline and watch interval must be finite; interval must be positive"
            )
        self._process, self._deadline = process, deadline
        self._clock, self._interval, self._shutdown = clock, interval_seconds, shutdown
        self._state_lock, self._stop_lock = Lock(), Lock()
        self._finished = Event()
        self._expired = False
        self._completed = False
        self._error: Exception | None = None
        self._thread = Thread(
            target=self._watch, name="simulation-total-budget", daemon=True
        )
        try:
            self._thread.start()
        except Exception:
            stop_owned_worker(process, shutdown)
            raise

    @property
    def expired(self) -> bool:
        with self._state_lock:
            return self._expired

    @property
    def error(self) -> Exception | None:
        with self._state_lock:
            return self._error

    def try_complete(self) -> bool:
        """Atomically choose completion or timeout; never reset the deadline."""
        with self._state_lock:
            if self._completed:
                return True
            if self._finished.is_set():
                return False
            if self._expired or self._clock() >= self._deadline:
                self._expired = True
                return False
            self._completed = True
            self._finished.set()
            return True

    def _watch(self) -> None:
        while not self._finished.is_set():
            with self._state_lock:
                if self._completed:
                    return
                remaining = self._deadline - self._clock()
                if remaining <= 0:
                    self._expired = True
            if remaining <= 0:
                try:
                    self.stop()
                except Exception as error:
                    with self._state_lock:
                        self._error = error
                return
            self._finished.wait(min(remaining, self._interval))

    def stop(self) -> None:
        """Join this object's watcher and confirm its owned process stopped."""
        self._finished.set()
        with self._stop_lock:
            stop_owned_worker(self._process, self._shutdown)
        if current_thread() is not self._thread:
            self._thread.join(
                timeout=self._shutdown.revoke_seconds
                + self._shutdown.terminate_seconds
                + self._shutdown.kill_seconds
                + self._interval
            )
            if self._thread.is_alive():
                raise RuntimeError("worker deadline watcher did not stop")

    def release_completed(self) -> None:
        """Disarm a completed job without terminating its reusable owned worker."""
        with self._state_lock:
            if not self._completed or self._expired or self._error is not None:
                raise RuntimeError(
                    "only an on-time completed job may release its worker"
                )
        self._thread.join(timeout=self._interval + 1)
        if self._thread.is_alive():
            raise RuntimeError("completed deadline watcher did not exit")
