# pyright: strict
"""Wall-paced asynchronous simulation; search cannot pause the object clock."""

from hashlib import sha256

from oilfield_energy.workflows.baseline_study.api import (
    DEADLINE_RESULT_POLICY,
    LibraryController,
    TaskLedger,
    advance_object,
    audit_tasks,
    single_storage_states,
    validate_observations,
    with_released_forecast,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    Decision,
    Frame,
    StepResult,
    StudyInput,
    StudyResult,
    TaskAudit,
)

from .contracts import AsyncRunResult, AsyncSettings, DecisionJob
from .flight import DecisionFlight
from .ports import Clock, DecisionWorker


def run_asynchronous(
    study: StudyInput,
    controller: LibraryController,
    worker: DecisionWorker,
    clock: Clock,
    settings: AsyncSettings,
) -> AsyncRunResult:
    if study.service_requests:
        raise ValueError("computation experiments do not support service calls")
    if (
        controller.study != study
        or study.settings.version != "deadline-full-call-study-v3"
    ):
        raise ValueError("asynchronous controller/input identity or contract differs")
    validate_observations(study)
    ledger = TaskLedger(study.tasks)
    states = single_storage_states(study.domain)
    initial_frame = with_released_forecast(
        study,
        Frame(
            minute=0,
            states=states,
            tasks=ledger.active(0),
            observed=study.observations[0],
        ),
    )
    initialization = controller.initialize(initial_frame)
    initial_path, initial_proofs = controller.retained, controller.proofs
    rows: list[StepResult] = []
    frames: list[Frame] = []
    flight = DecisionFlight(worker, clock)
    records = flight.records
    lateness: list[float] = []
    captured: CandidateProposal | None = None
    pending: int | None = None
    adopted_decision: Decision | None = None
    epoch = clock.now()
    asynchronous = settings.execution_mode == "asynchronous"

    def submit(frame: Frame) -> None:
        flight.start(
            DecisionJob(
                job_id=frame.minute,
                study=study,
                method=controller.method,
                frame=frame,
                retained=controller.retained,
                proven_tasks=controller.proven_tasks,
                proofs=controller.proofs,
                captured_reference=captured,
                budget_seconds=settings.budget_at(
                    frame.minute, study.settings.decision_budget_seconds
                ),
            )
        )

    def adopt(index: int, frame: Frame) -> None:
        nonlocal captured, adopted_decision
        record = records[index]
        assert record.decision is not None and record.budget_seconds is not None
        previous = controller.retained, controller.proven_tasks, controller.proofs
        begin = clock.now()
        admitted = controller.adopt_delayed(
            frame, record.decision, record.original_tasks
        )
        checked_decision = (
            controller.decide(frame, planning_available=False) if admitted else None
        )
        guard_seconds = clock.now() - begin
        if record.elapsed_seconds + guard_seconds > record.budget_seconds:
            controller.retained, controller.proven_tasks, controller.proofs = previous
            admitted = False
        adopted_decision = (
            (checked_decision if asynchronous else record.decision)
            if admitted
            else None
        )
        records[index] = record.model_copy(
            update={
                "adopted_minute": frame.minute if admitted else None,
                "admission_seconds": guard_seconds,
                "rejection_reason": ""
                if admitted
                else "actual state/task/decision gate or remaining computation budget rejected result",
            }
        )
        proposal = record.decision.candidate
        if (
            proposal is not None
            and proposal.source == "hierarchical-admm-strict-ac-v1"
            and proposal.commands is not None
            and proposal.plans
        ):
            captured = proposal

    try:
        for minute, observed in enumerate(study.observations):
            lateness.append(
                max(
                    0.0,
                    clock.now()
                    - epoch
                    - minute * settings.wall_seconds_per_object_minute,
                )
                if asynchronous
                else 0.0
            )
            frame = with_released_forecast(
                study,
                Frame(
                    minute=minute,
                    states=states,
                    tasks=ledger.active(minute),
                    observed=observed,
                ),
            )
            frames.append(frame)
            adopted_decision = None
            if pending is not None:
                adopt(pending, frame)
                pending = None
            if (
                not asynchronous
                and minute % study.settings.planning_interval_minutes == 0
            ):
                submit(frame)
                while flight.active:
                    completed = flight.poll()
                    if completed is not None:
                        adopt(completed, frame)
                    elif flight.active:
                        clock.wait(settings.poll_seconds)
            decision = adopted_decision or controller.decide(
                frame, planning_available=False
            )
            if (
                asynchronous
                and flight.job is None
                and minute % study.settings.planning_interval_minutes == 0
            ):
                submit(frame)
            row = advance_object(study, frame, decision)
            if asynchronous:
                boundary = (
                    epoch + (minute + 1) * settings.wall_seconds_per_object_minute
                )
                while clock.now() < boundary:
                    completed = flight.poll()
                    if completed is not None:
                        pending = completed
                    remaining = boundary - clock.now()
                    if remaining > 0:
                        clock.wait(min(settings.poll_seconds, remaining))
            rows.append(row)
            states = row.after
        if flight.job is not None:
            worker.stop()
            flight.record(
                "cancelled_at_end", "object experiment ended before worker completion"
            )
        if pending is not None:
            records[pending] = records[pending].model_copy(
                update={
                    "rejection_reason": "object experiment ended before next actuation node"
                }
            )
    finally:
        worker.stop()
    elapsed_wall = clock.now() - epoch
    lateness.append(
        max(0.0, elapsed_wall - len(rows) * settings.wall_seconds_per_object_minute)
        if asynchronous
        else 0.0
    )
    # Expensive independent deadline audits run after recording physical time.
    frames.append(
        Frame(
            minute=len(rows),
            states=states,
            tasks=ledger.active(len(rows)),
            observed=study.observations[-1],
        )
    )
    audits: list[TaskAudit] = []
    for frame in frames:
        assessment = audit_tasks(study, frame)
        audits.append(
            TaskAudit(
                minute=frame.minute,
                proofs=tuple(
                    p.model_copy(update={"full_event": None})
                    for p in assessment.values()
                ),
            )
        )
        ledger.observe(
            frame.minute,
            {k: (v.verdict, v.reason) for k, v in assessment.items()},
            witnesses={
                k: v.full_event
                for k, v in assessment.items()
                if v.full_event is not None
            },
        )
    total = (
        sum(
            (r.purchase_cny or 0.0) + r.curtailment_cny + r.throughput_cny for r in rows
        )
        if all(r.purchase_cny is not None for r in rows)
        else None
    )
    trajectory = StudyResult(
        fault_initialization_verified=initial_path is not None
        if study.faults
        else None,
        run_id=study.run_id,
        method=controller.method,
        seed=study.seed,
        input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
        domain_id=study.domain.context_id,
        candidate_source=study.candidate_source,
        initialization_seconds=initialization,
        initial_path=initial_path,
        initial_deadline_proofs=initial_proofs,
        steps=tuple(rows),
        tasks=ledger.results(),
        task_audits=tuple(audits),
        total_cost_cny=total,
        end_energy_mwh=tuple(s.energy_mwh for s in states),
        effective_configuration=(
            DEADLINE_RESULT_POLICY,
            f"owned {settings.execution_mode} whole-decision worker",
            "next-minute actuation with current state/original-task gate"
            if asynchronous
            else "same-node paused-object actuation with state/task recheck",
            "external evaluation after object timing",
        ),
        limitations=(
            "Finite common family; execution mode and actuation rule are explicitly recorded.",
            "Only unaccelerated asynchronous simulation with admissible scheduler lateness provides wall-time evidence; quality mode pauses the object clock.",
            "Initialization and post-run audits excluded from online compute and reported separately in experiment provenance.",
            "No hardware hard-real-time or field validation claim.",
        ),
    )
    return AsyncRunResult(
        settings=settings,
        trajectory=trajectory,
        decisions=tuple(records),
        object_elapsed_wall_seconds=elapsed_wall,
        scheduling_lateness_seconds=tuple(lateness),
        actuation_rule="next_minute_node_after_completed_decision_and_state_task_recheck"
        if asynchronous
        else "paused_object_same_node_after_completed_decision_and_state_task_recheck",
        timing_valid=asynchronous
        and settings.wall_seconds_per_object_minute == 60
        and max(lateness) <= settings.scheduling_tolerance_seconds,
    )
