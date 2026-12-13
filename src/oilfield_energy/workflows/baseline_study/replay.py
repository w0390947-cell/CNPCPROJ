# pyright: strict
"""Recompute saved evidence without searching a replacement control sequence."""

from hashlib import sha256

from oilfield_energy.modules.resources.api import point_box, tube_contains
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.cluster_execution.api import (
    TerminalCertificateCache,
    bind_cluster_domain,
    certify_cluster_terminal,
    certify_full_reserve_box,
    cluster_terminal_contains,
    project_cluster_endpoints,
)

from .checks import ablated_reserve, trial_step
from .contracts import (
    CandidateProposal,
    DeadlineProof,
    DeadlineTask,
    Decision,
    Frame,
    Method,
    StudyInput,
    StudyResult,
)
from .contracts_paths import (
    TrialPath as ClusterContinuation,
)
from .contracts_paths import (
    path_box_at as cluster_continuation_box_at,
)
from .domain_monitor import WITHDRAWAL_POLICY, observed_domain_exit
from .events import with_released_forecast
from .ledger import DEADLINE_RESULT_POLICY, TaskLedger
from .library import basic_deadline, command_at
from .physical_scope import single_storage_states
from .plant import advance_object, emergency_commands
from .ports import ObjectExecutor
from .service_replay import verify_services


def verify_task_proofs(
    study: StudyInput,
    path: ClusterContinuation,
    method: Method,
    tasks: tuple[DeadlineTask, ...],
    proofs: tuple[DeadlineProof, ...],
    *,
    required_task_ids: frozenset[str] | None = None,
    terminal_verifier: TerminalCertificateCache | None = None,
) -> None:
    """Recompute positives; fallback may leave only newly released tasks unknown.

    The caller must derive required IDs from previously adopted positive evidence.
    Omitting them retains the strict all-task admission check.
    """
    by_id = {p.task_id: p for p in proofs}
    if len(by_id) != len(proofs):
        raise ValueError("duplicate task evidence")
    if method == "B2-common":
        if proofs:
            raise ValueError("B2 unexpectedly carries a deadline gate")
        return
    for task in tasks:
        proof = by_id.get(task.task_id)
        if proof is None:
            raise ValueError("missing original deadline path evidence")
        if proof.verdict != "passed":
            if required_task_ids is None or task.task_id in required_task_ids:
                raise ValueError("missing original deadline path evidence")
            if (
                proof.verdict != "unknown"
                or not proof.reason
                or proof.full_event is not None
                or proof.ablated_event is not None
            ):
                raise ValueError("unproven new task carries invalid evidence")
            continue
        boxes = cluster_continuation_box_at(path, task.deadline_minute)
        if method == "B1-common":
            if basic_deadline(study, boxes, task) != proof:
                raise ValueError("basic deadline evidence differs")
        else:
            region = next(r for r in study.domain.regions if r.region == task.region)
            if task.required_mw > region.required_reserve_mw:
                raise ValueError("commitment exceeds frozen full product")
            if study.settings.profile not in ("full", "A1"):
                if (
                    proof.full_event is not None
                    or ablated_reserve(
                        study.domain,
                        boxes,
                        task.deadline_minute,
                        study.terminal,
                        study.settings.profile,
                        terminal_verifier=terminal_verifier,
                    )
                    != proof.ablated_event
                ):
                    raise ValueError("ablated deadline evidence differs")
                continue
            if (
                certify_full_reserve_box(
                    study.domain,
                    boxes,
                    task.deadline_minute,
                    study.terminal,
                    terminal_verifier=terminal_verifier,
                )
                != proof.full_event
            ):
                raise ValueError("stored full deadline path witness differs")


def verify_path(
    study: StudyInput,
    path: ClusterContinuation,
    *,
    terminal_verifier: TerminalCertificateCache | None = None,
) -> None:
    scope = "full" if study.settings.profile in ("full", "A1") else study.settings.profile
    if path.scope != scope or any(s.scope != scope for s in path.steps):
        raise ValueError("path check scope differs from declared ablation")
    if path.context_id != study.domain.context_id or len(path.commands) != len(path.steps):
        raise ValueError("stored research path identity/axes differ")
    if (
        path.terminal_commands != study.terminal
        or (terminal_verifier or certify_cluster_terminal)(study.domain, study.terminal)
        != path.terminal_proof_digest
    ):
        raise ValueError("stored terminal identity differs")
    boxes = path.initial
    for i, (u, stored) in enumerate(zip(path.commands, path.steps, strict=True)):
        checked = trial_step(study.domain, boxes, u, path.start_minute + i, study.settings.profile)
        if checked != stored:
            raise ValueError("stored physical path differs, including unexecuted tail")
        boxes = checked.endpoints
    if boxes != path.terminal or not cluster_terminal_contains(study.domain, boxes, study.terminal):
        raise ValueError("stored path does not reach the common terminal")


def verify_candidate_record(
    study: StudyInput,
    method: Method,
    frame: Frame,
    decision: Decision,
    previous_candidates: tuple[CandidateProposal, ...] = (),
) -> None:
    """Verify original candidate evidence at its submitted state, without resolving."""
    minute, states = frame.minute, frame.states
    if decision.candidate is not None or decision.source in ("economic", "corrected"):
        candidate = decision.candidate
        if candidate is None:
            raise ValueError("v2 decision has no common candidate record")
        if (
            candidate.frame_sha256
            and candidate.frame_sha256 != sha256(frame.model_dump_json().encode()).hexdigest()
        ):
            raise ValueError("candidate state identity differs")
        if (
            study.candidate_configuration_sha256
            and candidate.configuration_sha256 != study.candidate_configuration_sha256
        ):
            raise ValueError("candidate configuration identity differs")
        if (
            method == "P-common"
            and decision.source in ("economic", "corrected")
            and decision.command != candidate.commands
        ):
            raise ValueError("P adopted a command different from its candidate")
        if candidate.commands is not None and candidate.source in (
            "hierarchical-admm-strict-ac-v1",
            "hierarchical-minute-reference-v1",
        ):
            tracking = candidate.source == "hierarchical-minute-reference-v1"
            if not tracking and (candidate.recovery is None or not candidate.recovery.accepted):
                raise ValueError("hierarchical proposal lacks accepted regional recovery")
            if tuple(p.region for p in candidate.plans) != tuple(
                r.region for r in study.domain.regions
            ):
                raise ValueError("hierarchical regional plan axes differ")
            if any(
                not p.executable_plan
                or not p.time_minutes
                or (p.time_minutes[0] != minute if not tracking else p.time_minutes[0] > minute)
                for p in candidate.plans
            ):
                raise ValueError("hierarchical plan window/admission differs")
            index = 0
            if tracking:
                if (
                    not candidate.planning_step_minutes
                    or candidate.window_end_minute is None
                    or minute >= candidate.window_end_minute
                ):
                    raise ValueError("captured reference is expired or missing its time grid")
                if not any(
                    old.source == "hierarchical-admm-strict-ac-v1"
                    and old.commands is not None
                    and old.plans == candidate.plans
                    and old.planning_step_minutes == candidate.planning_step_minutes
                    and old.window_end_minute == candidate.window_end_minute
                    for old in previous_candidates
                ):
                    raise ValueError("minute reference has no previously captured economic plan")
                index = int(
                    (minute - candidate.plans[0].time_minutes[0]) // candidate.planning_step_minutes
                )
            targets = tuple(
                TubeCommand(
                    p_mw=tuple(p.resource_p_mw[x.resource_id][index] for x in r.devices.resources),
                    q_mvar=tuple(
                        p.resource_q_mvar[x.resource_id][index] for x in r.devices.resources
                    ),
                )
                for r, p in zip(study.domain.regions, candidate.plans, strict=True)
            )
            if (
                project_cluster_endpoints(study.domain, states, minute, targets)
                != candidate.commands
            ):
                raise ValueError("candidate command differs from recorded regional targets")


def replay_study(
    study: StudyInput,
    result: StudyResult,
    *,
    object_executor: ObjectExecutor | None = None,
    withdraw_on_domain_exit: bool = False,
    path_adoptions: tuple[tuple[int, ClusterContinuation], ...] = (),
) -> int:
    """Verify a trace; asynchronous ownership is checked by its outer verifier.

    That verifier supplies its independently admitted paths at actual adoption
    nodes. Each must match the executed path and prove every active task here.
    A standalone asynchronous projection can only recheck physics and task
    evidence, not worker ownership. A changed path in such a projection must
    reprove all active tasks; its origin requires replay_asynchronous.
    """
    adopted = dict(path_adoptions)
    asynchronous_projection = (
        "owned asynchronous whole-decision worker" in result.effective_configuration
    )
    if len(adopted) != len(path_adoptions) or any(
        not 0 <= minute < len(result.steps)
        or result.steps[minute].decision.source not in ("backup", "terminal")
        or result.steps[minute].decision.path != path
        for minute, path in path_adoptions
    ):
        raise ValueError("admitted path clock or executed identity differs")
    if withdraw_on_domain_exit != (WITHDRAWAL_POLICY in result.effective_configuration):
        raise ValueError("domain-exit withdrawal policy differs")
    if withdraw_on_domain_exit and (object_executor is None or study.service_requests):
        raise ValueError("domain-exit withdrawal requires an independent recovery/economic object")
    if (
        study.settings.version != "deadline-full-call-study-v3"
        or result.version != "deadline-full-call-result-v3"
    ):
        raise ValueError("v1/v2 records require their archived verifier")
    study = study.model_copy(update={"domain": bind_cluster_domain(study.domain)})
    terminal_verifier = TerminalCertificateCache()
    if (
        result.input_sha256 != sha256(study.model_dump_json().encode()).hexdigest()
        or result.domain_id != study.domain.context_id
        or result.run_id != study.run_id
        or result.seed != study.seed
    ):
        raise ValueError("study input identity differs")
    if (
        len(result.steps) != len(study.observations)
        or tuple(r.task for r in result.tasks) != study.tasks
    ):
        raise ValueError("missing object prefix or changed external obligations")
    paths = tuple(
        dict.fromkeys(
            p
            for p in (result.initial_path, *(row.decision.path for row in result.steps))
            if p is not None
        )
    )
    for path in paths:
        verify_path(study, path, terminal_verifier=terminal_verifier)
    states = single_storage_states(study.domain)
    if result.fault_initialization_verified != (
        result.initial_path is not None if study.faults else None
    ):
        raise ValueError("fault experiment initialization status differs")
    if result.initial_path is not None:
        if any(
            p.task_id not in {t.task_id for t in study.tasks if t.released_minute == 0}
            for p in result.initial_deadline_proofs
        ):
            raise ValueError("initial evidence names an unreleased or undeclared task")
        if result.initial_path.start_minute != 0 or result.initial_path.initial != tuple(
            point_box(s) for s in states
        ):
            raise ValueError("initial proof is not bound to the declared initial state")
        verify_task_proofs(
            study,
            result.initial_path,
            result.method,
            tuple(t for t in study.tasks if t.released_minute == 0),
            result.initial_deadline_proofs,
            terminal_verifier=terminal_verifier,
        )
    elif result.initial_deadline_proofs:
        raise ValueError("initial task evidence has no path")
    state_history = [states]
    guaranteed = {p.task_id for p in result.initial_deadline_proofs if p.verdict == "passed"}
    retained = result.initial_path
    withdrawal = ""
    for minute, row in enumerate(result.steps):
        if row.minute != minute or row.before != states:
            raise ValueError("object time/state chain differs")
        active = tuple(t for t in study.tasks if t.released_minute <= minute <= t.deadline_minute)
        frame = Frame(
            minute=minute,
            states=states,
            tasks=active,
            observed=study.observations[minute],
        )
        decision = row.decision
        if any(
            p.task_id not in {t.task_id for t in study.tasks if t.released_minute <= minute}
            for p in decision.deadline_proofs
        ):
            raise ValueError("decision evidence names an unreleased or undeclared task")
        frame = with_released_forecast(study, frame)
        if withdraw_on_domain_exit and minute and not withdrawal:
            withdrawal = observed_domain_exit(result.steps[minute - 1], frame)
        if withdrawal and (
            decision.source != "emergency"
            or decision.reason != withdrawal
            or decision.library_id != "observed-domain-exit"
        ):
            raise ValueError("observed domain exit did not latch emergency withdrawal")
        if decision.method != result.method or decision.minute != minute:
            raise ValueError("decision method/time differs")
        verify_candidate_record(
            study,
            result.method,
            frame,
            decision,
            tuple(
                r.decision.candidate
                for r in result.steps[:minute]
                if r.decision.candidate is not None
            ),
        )
        if decision.source == "emergency":
            if decision.path is not None or decision.command != emergency_commands(study, frame):
                raise ValueError("emergency action differs from the common policy")
        elif decision.source != "reserve":
            path = decision.path
            if path is None or decision.command != command_at(study, path, minute):
                raise ValueError("executed command differs from its saved path")
            if not all(
                tube_contains(b, s)
                for b, s in zip(cluster_continuation_box_at(path, minute), states, strict=True)
            ):
                raise ValueError("actual state is outside the retained path box")
            fallback = decision.source in ("backup", "terminal")
            if minute in adopted:
                retained = adopted[minute]
            projected_replacement = asynchronous_projection and path != retained
            if (
                fallback
                and not study.service_requests
                and path != retained
                and not projected_replacement
            ):
                raise ValueError("fallback differs from the previously retained path")
            verify_task_proofs(
                study,
                path,
                result.method,
                active,
                decision.deadline_proofs,
                required_task_ids=frozenset(guaranteed)
                if fallback and minute not in adopted and not projected_replacement
                else None,
                terminal_verifier=terminal_verifier,
            )
            guaranteed.update(p.task_id for p in decision.deadline_proofs if p.verdict == "passed")
            retained = path
        actual = (object_executor or advance_object)(study, frame, row.decision)
        if actual != row:
            raise ValueError("saved object trajectory or accounting differs")
        states = row.after
        state_history.append(states)
    verify_services(study, result, terminal_verifier=terminal_verifier)
    if tuple(a.minute for a in result.task_audits) != tuple(range(len(result.steps) + 1)):
        raise ValueError("task observation history has missing clock nodes")
    ledger = TaskLedger(
        study.tasks, seal_deadline=DEADLINE_RESULT_POLICY in result.effective_configuration
    )
    for audit in result.task_audits:
        active = ledger.active(audit.minute)
        if tuple(p.task_id for p in audit.proofs) != tuple(t.task_id for t in active):
            raise ValueError("task observation history changes original obligations")
        if any(p.verdict == "failed" for p in audit.proofs):
            raise ValueError(
                "negative physical capability proof is not implemented by this evaluator"
            )
        witnesses = {}
        if any(p.verdict == "passed" for p in audit.proofs):
            event = certify_full_reserve_box(
                study.domain,
                tuple(point_box(s) for s in state_history[audit.minute]),
                audit.minute,
                study.terminal,
                terminal_verifier=terminal_verifier,
            )
            witnesses = {p.task_id: event for p in audit.proofs if p.verdict == "passed"}
        ledger.observe(
            audit.minute,
            {p.task_id: (p.verdict, p.reason) for p in audit.proofs},
            witnesses=witnesses,
        )
    if ledger.results() != result.tasks:
        raise ValueError(
            "task first recovery/deadline record differs from observations or full witness"
        )
    for row in result.tasks:
        if row.first_full_minute is not None or row.deadline_verdict == "passed":
            region = next(r for r in study.domain.regions if r.region == row.task.region)
            if row.task.required_mw > region.required_reserve_mw:
                raise ValueError("observed task exceeds frozen full product")
        if row.first_full_minute is not None:
            minute = row.first_full_minute
            if not row.task.released_minute <= minute <= row.task.deadline_minute:
                raise ValueError("first recovery is outside task observation interval")
            if row.first_full_witness != certify_full_reserve_box(
                study.domain,
                tuple(point_box(s) for s in state_history[minute]),
                minute,
                study.terminal,
                terminal_verifier=terminal_verifier,
            ):
                raise ValueError("first recovery has no matching full witness")
        if row.deadline_verdict == "passed":
            if row.evaluated_minute != row.task.deadline_minute or row.deadline_witness is None:
                raise ValueError("deadline pass has no exact-node full witness")
            states_at_deadline = state_history[row.task.deadline_minute]
            event = certify_full_reserve_box(
                study.domain,
                tuple(point_box(s) for s in states_at_deadline),
                row.task.deadline_minute,
                study.terminal,
                terminal_verifier=terminal_verifier,
            )
            if event != row.deadline_witness:
                raise ValueError("deadline full-call witness differs")
    if result.end_energy_mwh != tuple(s.energy_mwh for s in states):
        raise ValueError("terminal inventory differs")
    total = (
        sum(
            row.purchase_cny + row.curtailment_cny + row.throughput_cny
            for row in result.steps
            if row.purchase_cny is not None
        )
        if all(row.purchase_cny is not None for row in result.steps)
        else None
    )
    if total != result.total_cost_cny:
        raise ValueError("total bill differs")
    return len(result.steps)
