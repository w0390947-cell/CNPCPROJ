# pyright: strict
"""One owned decision in flight; independent of object and numerical model clocks."""

from .contracts import DecisionJob, AsyncDecisionRecord
from .ports import Clock, DecisionWorker


class DecisionFlight:
    def __init__(self, worker: DecisionWorker, clock: Clock):
        self.worker, self.clock = worker, clock
        self.job: DecisionJob | None = None
        self.started = 0.0
        self.records: list[AsyncDecisionRecord] = []

    @property
    def active(self) -> bool:
        return self.job is not None

    def start(self, job: DecisionJob) -> None:
        self.started = self.clock.now()
        self.job = job
        self.worker.start(job)

    def record(self, status: str, reason: str) -> None:
        assert self.job is not None
        self.records.append(
            self.base().model_copy(
                update={"status": status, "rejection_reason": reason}
            )
        )
        self.job = None

    def base(self) -> AsyncDecisionRecord:
        assert self.job is not None
        job = self.job
        return AsyncDecisionRecord(
            job_id=job.job_id,
            submitted_minute=job.frame.minute,
            elapsed_seconds=self.clock.now() - self.started,
            status="completed",
            original_tasks=job.frame.tasks,
            budget_seconds=job.budget,
            fault_kinds=tuple(
                f.kind
                for f in job.study.faults
                if f.start_minute <= job.frame.minute < f.end_minute
            ),
        )

    def poll(self) -> int | None:
        job = self.job
        if job is None:
            return None
        if self.clock.now() - self.started >= job.budget:
            self.worker.stop()
            self.record("timeout", "owned worker exceeded total end-to-end budget")
            return None
        try:
            answer = self.worker.poll()
            if answer is not None and (
                answer.minute != job.frame.minute or answer.method != job.method
            ):
                raise RuntimeError("worker decision belongs to another submitted job")
        except (TimeoutError, RuntimeError) as exc:
            self.worker.stop()
            self.record(
                "timeout" if isinstance(exc, TimeoutError) else "worker_failed",
                str(exc),
            )
            return None
        if answer is None:
            return None
        self.worker.finish()
        if self.clock.now() - self.started > job.budget:
            self.worker.stop()
            self.record("timeout", "serialization/receipt/release exceeded budget")
            return None
        self.records.append(self.base().model_copy(update={"decision": answer}))
        self.job = None
        return len(self.records) - 1
