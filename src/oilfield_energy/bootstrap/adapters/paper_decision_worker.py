"""Owned, one-shot process adapter for asynchronous paper decisions."""

from pathlib import Path
from collections.abc import Callable
from typing import TypeVar, Literal

import subprocess
import sys
from time import perf_counter, sleep
from oilfield_energy.runtime.worker_deadline import WorkerDeadline
from oilfield_energy.runtime.worker_process import stop_owned_worker

from oilfield_energy.workflows.baseline_study.contracts import Decision
from oilfield_energy.workflows.paper_realtime.contracts import DecisionJob, LaunchMode
from .baseline_planner_contracts import PackagedStudyRecipe

T = TypeVar("T")


class WallClock:
    def now(self) -> float:
        return perf_counter()

    def wait(self, seconds: float) -> None:
        sleep(seconds)


class OwnedDecisionWorker:
    """Retains each request/log/result; never signals a process not owned here.

    Child numerical libraries run inside this process (no nested workers).
    A failed bounded stop propagates; it cannot be recorded as successful cleanup.
    """

    def __init__(
        self,
        directory: Path,
        recipe: PackagedStudyRecipe | None,
        launch_mode: LaunchMode = "cold_process",
        task_kind: Literal["decision", "reference"] = "decision",
    ):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=False)
        self.recipe = recipe
        self.launch_mode = launch_mode
        self.task_kind = task_kind
        self.generation = 0
        self.resident: Path | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self.session: Path | None = None
        self.deadline: WorkerDeadline | None = None

    def _launch(self, session: Path) -> None:
        arguments = [
            sys.executable,
            "-m",
            "oilfield_energy.entrypoints.paper_decision_worker",
            str(session),
            "--managed",
        ]
        if self.task_kind == "reference":
            arguments += ["--reference"]
        if self.launch_mode != "cold_process":
            arguments += ["--resident", self.launch_mode]
        with (session / "worker.log").open("xb") as log:
            self.process = subprocess.Popen(
                arguments,
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW
                if sys.platform == "win32"
                else 0,
                bufsize=0,
            )

    def _resident_start(self) -> None:
        self.resident = self.directory / f"process-{self.generation}"
        self.generation += 1
        self.resident.mkdir()
        if self.recipe is not None:
            (self.resident / "recipe.json").write_text(
                self.recipe.model_dump_json(), encoding="utf-8"
            )
        self._launch(self.resident)

    def initialize(self, seconds: float) -> float:
        """Preload resident libraries once; account separately from online jobs."""
        if self.launch_mode == "cold_process":
            return 0.0
        begin = perf_counter()
        self._resident_start()
        assert self.resident is not None and self.process is not None
        try:
            while not (self.resident / "ready").exists():
                if self.process.poll() is not None or perf_counter() - begin >= seconds:
                    raise RuntimeError(
                        "resident initialization failed or exceeded initialization budget"
                    )
                sleep(0.01)
        except BaseException:
            self.stop()
            raise
        return perf_counter() - begin

    def start(self, job: DecisionJob) -> None:
        self.start_payload(job.job_id, job.model_dump_json(), job.budget)

    def start_payload(self, job_id: int, payload: str, budget: float) -> None:
        if self.session is not None:
            raise RuntimeError("owned worker already active")
        started = perf_counter()
        session = self.directory / str(job_id)
        session.mkdir(exist_ok=False)
        (session / "job.json").write_text(payload, encoding="utf-8")
        if self.recipe is not None:
            (session / "recipe.json").write_text(
                self.recipe.model_dump_json(), encoding="utf-8"
            )
        if self.launch_mode == "cold_process":
            self._launch(session)
        elif self.process is None:
            self._resident_start()
        assert self.process is not None
        self.session = session
        self.deadline = WorkerDeadline(
            self.process, started + budget, clock=perf_counter
        )
        if self.launch_mode != "cold_process":
            assert self.resident is not None
            pending = self.resident / "request.pending"
            pending.write_text('{"job":"' + str(job_id) + '"}', encoding="ascii")
            pending.replace(self.resident / "request.json")

    def poll(self) -> Decision | None:
        return self.poll_with(Decision.model_validate_json)

    def poll_with(self, parse: Callable[[bytes], T]) -> T | None:
        if self.process is None or self.session is None:
            raise RuntimeError("no owned worker")
        if self.deadline is not None and self.deadline.expired:
            raise TimeoutError("independent owned-worker deadline expired")
        code = self.process.poll()
        output = self.session / "decision.json"
        if code is None and (
            self.launch_mode == "cold_process" or not output.is_file()
        ):
            return None
        if (code is not None and code != 0) or not output.is_file():
            raise RuntimeError(
                f"decision worker exited {code}; inspect {self.session / 'worker.log'}"
            )
        try:
            decision = parse(output.read_bytes())
        except PermissionError:
            # Windows may briefly retain a sharing lock after atomic publication.
            # The independent deadline remains armed while receipt is retried.
            return None
        except ValueError as exc:
            raise RuntimeError("invalid worker decision artifact") from exc
        if self.deadline is None or not self.deadline.try_complete():
            raise TimeoutError("result receipt exceeded independent worker deadline")
        return decision

    def finish(self) -> None:
        """Acknowledge receipt; only successful resident workers survive jobs."""
        if self.launch_mode == "cold_process":
            self.stop()
            return
        if self.deadline is None:
            raise RuntimeError("no completed job to release")
        self.deadline.release_completed()
        self.deadline = None
        self.session = None

    def stop(self) -> None:
        process = self.process
        if process is None:
            return
        if self.deadline is not None:
            self.deadline.stop()
            if self.deadline.error is not None:
                raise RuntimeError(
                    "independent worker deadline stop failed"
                ) from self.deadline.error
        else:
            stop_owned_worker(process)
        self.process = None
        self.session = None
        self.deadline = None
