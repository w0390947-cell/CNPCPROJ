# pyright: strict
"""Recheck saved asynchronous proposals, adoption nodes and physical trajectory."""

from oilfield_energy.workflows.baseline_study.api import (
    LibraryController,
    TaskLedger,
    replay_study,
    verify_candidate_record,
    verify_path,
    verify_task_proofs,
    with_released_forecast,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    Frame,
    StudyInput,
)

from .contracts import AsyncRunResult


def replay_asynchronous(
    study: StudyInput, result: AsyncRunResult, controller: LibraryController
) -> int:
    if controller.study != study or controller.method != result.trajectory.method:
        raise ValueError("replay controller identity differs")
    rows = result.trajectory.steps
    ledger = TaskLedger(study.tasks)
    seen: set[int] = set()
    adopted: set[int] = set()
    candidates: list[CandidateProposal] = []
    last_submission = -1
    for record in result.decisions:
        minute = record.submitted_minute
        if (
            record.job_id in seen
            or record.job_id != minute
            or not last_submission < minute < len(rows)
        ):
            raise ValueError("worker identity/clock differs")
        last_submission = minute
        seen.add(record.job_id)
        if record.original_tasks != ledger.active(minute):
            raise ValueError("worker original tasks differ")
        budget = result.settings.budget_at(minute, study.settings.decision_budget_seconds)
        if record.budget_seconds is not None and record.budget_seconds != budget:
            raise ValueError("recorded computation budget differs")
        faults = tuple(f.kind for f in study.faults if f.start_minute <= minute < f.end_minute)
        if result.version == "paper-computation-result-v2" and record.fault_kinds != faults:
            raise ValueError("recorded fault identity differs")
        decision = record.decision
        if record.status != "completed":
            if decision is not None or record.adopted_minute is not None:
                raise ValueError("unsuccessful worker supplied an adopted decision")
            continue
        if (
            decision is None
            or decision.minute != minute
            or decision.method != controller.method
            or record.elapsed_seconds > budget
        ):
            raise ValueError("completed decision identity or budget differs")
        frame = with_released_forecast(
            study,
            Frame(
                minute=minute,
                states=rows[minute].before,
                tasks=ledger.active(minute),
                observed=study.observations[minute],
            ),
        )
        verify_candidate_record(study, controller.method, frame, decision, tuple(candidates))
        if decision.candidate is not None:
            candidates.append(decision.candidate)
        if decision.path is not None:
            verify_path(study, decision.path)
            verify_task_proofs(
                study,
                decision.path,
                controller.method,
                record.original_tasks,
                decision.deadline_proofs,
                required_task_ids=frozenset(
                    p.task_id
                    for p in (
                        *result.trajectory.initial_deadline_proofs,
                        *(p for row in rows[:minute] for p in row.decision.deadline_proofs),
                    )
                    if p.verdict == "passed"
                )
                if decision.source in ("backup", "terminal")
                else None,
            )
            if decision.source in ("economic", "corrected") and (
                decision.path.start_minute != minute
                or not controller.adopt_delayed(frame, decision, record.original_tasks)
            ):
                raise ValueError("original decision path is not bound to submitted state/tasks")
        at = record.adopted_minute
        if at is not None:
            if (
                not (
                    minute < at < len(rows)
                    if result.settings.execution_mode == "asynchronous"
                    else at == minute < len(rows)
                )
                or at in adopted
                or record.elapsed_seconds + record.admission_seconds > budget
            ):
                raise ValueError("adoption clock/budget differs")
            adopted.add(at)
            actual = with_released_forecast(
                study,
                Frame(
                    minute=at,
                    states=rows[at].before,
                    tasks=ledger.active(at),
                    observed=study.observations[at],
                ),
            )
            if (
                not controller.adopt_delayed(actual, decision, record.original_tasks)
                or rows[at].decision.path != decision.path
            ):
                raise ValueError("saved delayed adoption fails actual-state/task gate")
    if len(result.scheduling_lateness_seconds) != len(rows) + 1 or any(
        x < 0 for x in result.scheduling_lateness_seconds
    ):
        raise ValueError("missing or negative scheduler observations")
    expected_rule = (
        "next_minute_node_after_completed_decision_and_state_task_recheck"
        if result.settings.execution_mode == "asynchronous"
        else "paused_object_same_node_after_completed_decision_and_state_task_recheck"
    )
    if result.actuation_rule != expected_rule:
        raise ValueError("actuation rule differs from computation mode")
    expected_timing = (
        result.settings.execution_mode == "asynchronous"
        and result.settings.wall_seconds_per_object_minute == 60
        and max(result.scheduling_lateness_seconds) <= result.settings.scheduling_tolerance_seconds
    )
    if result.timing_valid != expected_timing:
        raise ValueError("timing validity contradicts recorded clock scale/lateness")
    retained = result.trajectory.initial_path
    for row in rows:
        for record in result.decisions:
            if record.adopted_minute == row.minute and record.decision is not None:
                retained = record.decision.path
        if row.decision.source != "emergency" and row.decision.path != retained:
            raise ValueError("executed path has no admitted owned-worker origin")
    return replay_study(
        study,
        result.trajectory,
        path_adoptions=tuple(
            (record.adopted_minute, record.decision.path)
            for record in result.decisions
            if record.adopted_minute is not None
            and record.decision is not None
            and record.decision.path is not None
        )
        if result.settings.execution_mode == "asynchronous"
        else (),
    )
