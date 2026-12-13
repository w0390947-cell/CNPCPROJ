# pyright: strict
"""Pairable offline execution; external tasks and object time belong to the experiment."""

from hashlib import sha256

from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.workflows.cluster_execution.api import (
    TerminalCertificateCache,
    bind_cluster_domain,
    certify_full_reserve_box,
)

from .budget import Budget
from .contracts import (
    DeadlineProof,
    Decision,
    Frame,
    Method,
    StepResult,
    StudyInput,
    StudyResult,
    TaskAudit,
    Verdict,
)
from .controller import LibraryController
from .domain_monitor import WITHDRAWAL_POLICY, observed_domain_exit
from .events import with_released_forecast
from .ledger import DEADLINE_RESULT_POLICY, TaskLedger
from .physical_scope import single_storage_states
from .plant import advance_object
from .ports import CandidateProvider, LibraryOptimizer, ObjectExecutor
from .services import ServiceSession


def validate_observations(study: StudyInput) -> None:
    for minute, observed in enumerate(study.observations):
        for r, actual in zip(study.domain.regions, observed, strict=True):
            declared = r.forecasts[min(minute, len(r.forecasts) - 1)]
            for key in ("load_p_mw", "load_q_mvar"):
                values, bounds = getattr(actual, key), getattr(declared, key)
                if len(values) != len(bounds) or any(
                    a.low != a.high or a.low < b.low or a.high > b.high
                    for a, b in zip(values, bounds, strict=True)
                ):
                    raise ValueError("held actual input must be a point inside its declared box")
            if len(actual.available_mw) != len(r.devices.resources) or any(
                a < b or a > resource.p.high
                for a, b, resource in zip(
                    actual.available_mw,
                    declared.available_mw,
                    r.devices.resources,
                    strict=True,
                )
                if resource.kind in ("wind", "pv")
            ):
                raise ValueError(
                    "actual availability is outside the declared firm/capability domain"
                )


def audit_tasks(
    study: StudyInput, frame: Frame, *, terminal_verifier: TerminalCertificateCache | None = None
) -> dict[str, DeadlineProof]:
    verdicts: dict[str, DeadlineProof] = {}
    if not frame.tasks:
        return verdicts
    budget = Budget(study.settings.evaluation_budget_seconds)
    event = None
    try:
        event = certify_full_reserve_box(
            study.domain,
            tuple(point_box(s) for s in frame.states),
            frame.minute,
            study.terminal,
            terminal_verifier=terminal_verifier,
        )
        budget.check()
        common: tuple[Verdict, str] = (
            "passed",
            "whole-call and common-return witness found",
        )
    except (ValueError, TimeoutError) as exc:
        common = ("unknown", str(exc))
    for task in frame.tasks:
        region = next(r for r in study.domain.regions if r.region == task.region)
        verdict, reason = (
            common
            if task.required_mw <= region.required_reserve_mw
            else ("unknown", "enhanced commitment outside frozen product")
        )
        verdicts[task.task_id] = DeadlineProof(
            task_id=task.task_id,
            verdict=verdict,
            reason=reason,
            full_event=event if verdict == "passed" else None,
        )
    return verdicts


def run_study(
    study: StudyInput,
    method: Method,
    optimizer: LibraryOptimizer,
    candidate: CandidateProvider,
    *,
    unavailable_minutes: frozenset[int] = frozenset(),
    object_executor: ObjectExecutor | None = None,
    withdraw_on_domain_exit: bool = False,
) -> StudyResult:
    if withdraw_on_domain_exit and (object_executor is None or study.service_requests):
        raise ValueError("domain-exit withdrawal requires an independent recovery/economic object")
    if study.settings.version != "deadline-full-call-study-v3":
        raise ValueError(
            "v1/v2 experiments require their archived implementation; no silent candidate-library upgrade"
        )
    domain = bind_cluster_domain(study.domain)
    study = study.model_copy(update={"domain": domain})
    validate_observations(study)
    ledger = TaskLedger(study.tasks)
    controller = LibraryController(study, method, optimizer, candidate)
    observer_terminal = TerminalCertificateCache()
    service = ServiceSession(study, method)
    states = single_storage_states(domain)
    frame = Frame(minute=0, states=states, tasks=ledger.active(0), observed=study.observations[0])
    frame = with_released_forecast(study, frame)
    initialization = controller.initialize(frame)
    initial_path, initial_proofs = controller.retained, controller.proofs
    rows: list[StepResult] = []
    audits: list[TaskAudit] = []
    withdrawal = ""
    for minute, observed in enumerate(study.observations):
        frame = Frame(minute=minute, states=states, tasks=ledger.active(minute), observed=observed)
        frame = with_released_forecast(study, frame)
        assessment = audit_tasks(study, frame, terminal_verifier=observer_terminal)
        audits.append(
            TaskAudit(
                minute=minute,
                proofs=tuple(
                    p.model_copy(update={"full_event": None}) for p in assessment.values()
                ),
            )
        )
        ledger.observe(
            minute,
            {k: (v.verdict, v.reason) for k, v in assessment.items()},
            witnesses={k: v.full_event for k, v in assessment.items() if v.full_event is not None},
        )
        faults = tuple(f for f in study.faults if f.start_minute <= minute < f.end_minute)
        if withdraw_on_domain_exit and rows and not withdrawal:
            withdrawal = observed_domain_exit(rows[-1], frame)
        decision = (
            Decision(
                method=method,
                minute=minute,
                command=None,
                source="emergency",
                elapsed_seconds=0,
                library_id="observed-domain-exit",
                options_built=0,
                reason=withdrawal,
            )
            if withdrawal
            else (service.decide(frame, controller) if study.service_requests else None)
        )
        if decision is None:
            decision = controller.decide(
                frame,
                planning_available=minute % study.settings.planning_interval_minutes == 0
                and minute not in unavailable_minutes,
                candidate_available=not any(f.kind == "candidate_unavailable" for f in faults),
                force_timeout=any(f.kind == "decision_timeout" for f in faults),
                adverse_command=next(
                    (f.commands for f in faults if f.kind == "adverse_candidate"), None
                ),
                adverse_search=any(
                    f.kind == "adverse_candidate" and f.commands is None for f in faults
                ),
            )
        # Object propagation and evaluator never call an optimizer to repair the action.
        row = (object_executor or advance_object)(study, frame, decision)
        service.observe(frame, row, controller)
        rows.append(row)
        states = row.after
    end = len(rows)
    frame = Frame(
        minute=end,
        states=states,
        tasks=ledger.active(end),
        observed=study.observations[-1],
    )
    assessment = audit_tasks(study, frame, terminal_verifier=observer_terminal)
    service.update_return(frame)
    audits.append(
        TaskAudit(
            minute=end,
            proofs=tuple(p.model_copy(update={"full_event": None}) for p in assessment.values()),
        )
    )
    ledger.observe(
        end,
        {k: (v.verdict, v.reason) for k, v in assessment.items()},
        witnesses={k: v.full_event for k, v in assessment.items() if v.full_event is not None},
    )
    costs = [r.purchase_cny for r in rows]
    return StudyResult(
        fault_initialization_verified=initial_path is not None if study.faults else None,
        service_records=tuple(service.records),
        run_id=study.run_id,
        method=method,
        seed=study.seed,
        input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
        domain_id=domain.context_id,
        candidate_source=study.candidate_source,
        initialization_seconds=initialization,
        initial_path=initial_path,
        initial_deadline_proofs=initial_proofs,
        steps=tuple(rows),
        tasks=ledger.results(),
        task_audits=tuple(audits),
        total_cost_cny=sum(
            float(p) + r.curtailment_cny + r.throughput_cny
            for p, r in zip(costs, rows, strict=True)
            if p is not None
        )
        if all(p is not None for p in costs)
        else None,
        end_energy_mwh=tuple(s.energy_mwh for s in states),
        effective_configuration=(
            DEADLINE_RESULT_POLICY,
            "check profile=" + study.settings.profile + "; external evaluator=full",
            "same fixed terminal and finite prefix family",
            "physical-only path verification; no hidden v6 reserve gate",
            "deadline=full call plus common return"
            if method in ("P-common", "B3-common")
            else "deadline=basic device reserve"
            if method == "B1-common"
            else "no deadline restriction in filter",
            "external deadline ledger never closes on early recovery",
            "unproven new tasks preserve retained original guarantees",
            "actual service admission requires terminal standby",
            "shared emergency withdraws service and continues object propagation",
            "selection objective=robust cost upper surrogate; bill=executed trace quadrature",
        )
        + ((WITHDRAWAL_POLICY,) if withdraw_on_domain_exit else ()),
        limitations=(
            "Finite common open-loop prefix library, heuristic physical terminal tails; not continuous nonlinear MPC optimum.",
            "Candidate provenance and common library coverage must be reviewed before manuscript comparisons.",
            "Sampling observes violations; absence of samples alone is not an interval proof.",
            object_executor.description
            if object_executor is not None
            else "Same-model verifier, not E7 independent model validation.",
            "Paused simulation clock during computation; deadline discard is not asynchronous real-time validation.",
            "No L1/L2 reproduction, R1 benchmark, A3/A4 or E1-E8 publication validation claimed by this runner.",
        ),
    )
