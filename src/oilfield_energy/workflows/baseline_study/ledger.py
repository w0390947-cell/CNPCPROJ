# pyright: strict
"""External deadline obligations survive early recovery and controller changes."""

from oilfield_energy.workflows.cluster_execution.contracts import ClusterReserveEvent

from .contracts import DeadlineTask, TaskResult, Verdict

DEADLINE_RESULT_POLICY = "original deadline result sealed after observation"


class TaskLedger:
    def __init__(self, tasks: tuple[DeadlineTask, ...], *, seal_deadline: bool = True):
        if len({t.task_id for t in tasks}) != len(tasks):
            raise ValueError("duplicate task ID")
        self._rows = {t.task_id: TaskResult(task=t) for t in tasks}
        self._clock = -1
        self._seal_deadline = seal_deadline

    def active(self, minute: int) -> tuple[DeadlineTask, ...]:
        return tuple(
            row.task
            for row in self._rows.values()
            if row.task.released_minute <= minute <= row.task.deadline_minute
        )

    def observe(
        self,
        minute: int,
        verdicts: dict[str, tuple[Verdict, str]],
        *,
        witnesses: dict[str, ClusterReserveEvent] | None = None,
    ) -> None:
        if minute < self._clock:
            raise ValueError("external task clock moved backwards")
        for key, row in self._rows.items():
            if self._seal_deadline and row.deadline_verdict is not None:
                continue
            t = row.task
            if minute < t.released_minute:
                continue
            verdict, reason = verdicts.get(key, ("unknown", "no full-call evidence"))
            first = row.first_full_minute
            if first is None and verdict == "passed" and minute <= t.deadline_minute:
                first = minute
            deadline, evaluated = row.deadline_verdict, row.evaluated_minute
            if deadline is None and minute >= t.deadline_minute:
                deadline = verdict if minute == t.deadline_minute else "unknown"
                evaluated = minute
                if minute > t.deadline_minute:
                    reason = "original deadline was not observed"
            self._rows[key] = row.model_copy(
                update={
                    "first_full_minute": first,
                    "first_full_witness": (witnesses or {}).get(key)
                    if row.first_full_minute is None and first == minute
                    else row.first_full_witness,
                    "deadline_verdict": deadline,
                    "evaluated_minute": evaluated,
                    "reason": reason,
                    "deadline_witness": (witnesses or {}).get(key)
                    if minute == t.deadline_minute and verdict == "passed"
                    else row.deadline_witness,
                }
            )
        self._clock = minute

    def results(self) -> tuple[TaskResult, ...]:
        return tuple(self._rows.values())
