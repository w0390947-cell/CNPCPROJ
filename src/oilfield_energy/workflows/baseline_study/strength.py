# pyright: strict
"""Exhaustive finite-family oracle independent of the SCIP selection encoding."""

from .contracts import (
    CandidateProposal,
    Frame,
    Method,
    StudyInput,
    StrengthCheck,
    StrengthReport,
)
from .controller import LibraryController
from .library_audit import audit_library
from .ports import LibraryOptimizer
from .events import released_forecast


def verify_common_strength(
    study: StudyInput,
    frame: Frame,
    candidate: CandidateProposal,
    optimizer: LibraryOptimizer,
    *,
    seconds: float,
) -> StrengthReport:
    if (
        frame.minute >= len(study.observations)
        or frame.observed != study.observations[frame.minute]
    ):
        raise ValueError("common-state audit requires this clock's observed input")
    if frame.tasks != tuple(
        t for t in study.tasks if t.released_minute <= frame.minute <= t.deadline_minute
    ):
        raise ValueError("common-state audit cannot omit an active original obligation")
    if frame.forecast_release != released_forecast(study, frame.minute):
        raise ValueError("common-state audit forecast publication differs")
    extra = ((candidate.commands,),) if candidate.commands is not None else ()
    enriched = study.model_copy(
        update={"prefixes": tuple(dict.fromkeys((*study.prefixes, *extra)))}
    )
    report = audit_library(enriched, frame, seconds=seconds)
    rows = [e for e in report.entries if e.physical == "passed"]
    checks: list[StrengthCheck] = []
    methods: tuple[Method, ...] = ("P-common", "B1-common", "B2-common", "B3-common")
    for method in methods:
        eligible = [
            r
            for r in rows
            if method == "B2-common"
            or (
                r.basic_tasks == "passed"
                if method == "B1-common"
                else r.full_tasks == "passed"
            )
        ]
        if method in ("P-common", "B2-common"):
            if candidate.commands is None:
                eligible = []
            else:
                distances: dict[str, float] = {}
                for r in eligible:
                    assert r.path is not None
                    command = r.path.commands[0] if r.path.commands else study.terminal
                    distances[r.prefix_id] = sum(
                        abs(a - b)
                        for u, v in zip(command, candidate.commands, strict=True)
                        for a, b in zip(
                            (*u.p_mw, *u.q_mvar), (*v.p_mw, *v.q_mvar), strict=True
                        )
                    )
                best = (
                    0.0
                    if method == "P-common"
                    else min(distances.values(), default=0.0)
                )
                eligible = [
                    r for r in eligible if distances[r.prefix_id] <= best + 1e-12
                ]
        best_cost = min(
            (
                r.objective_upper_cny
                for r in eligible
                if r.objective_upper_cny is not None
            ),
            default=None,
        )
        configured = study.model_copy(
            update={
                "settings": study.settings.model_copy(
                    update={"decision_budget_seconds": seconds}
                )
            }
        )
        decision = LibraryController(
            configured, method, optimizer, lambda frame, seconds: candidate
        ).decide(frame)
        gap = None
        selected = (
            next((r for r in eligible if r.path == decision.path), None)
            if decision.path is not None
            else None
        )
        if (
            selected is not None
            and selected.objective_upper_cny is not None
            and best_cost is not None
        ):
            gap = selected.objective_upper_cny - best_cost
        correct = (
            abs(gap) <= 1e-7
            if gap is not None
            else best_cost is None and decision.source == "emergency"
        )
        unknown = report.exhausted or decision.elapsed_seconds > seconds
        checks.append(
            StrengthCheck(
                method=method,
                decision=decision,
                expected_best_cny=best_cost,
                selected_gap_cny=gap,
                verdict="unknown" if unknown else "passed" if correct else "failed",
                reason="budget incomplete"
                if unknown
                else "exhaustive finite-family comparison; no continuous optimum claim",
            )
        )
    return StrengthReport(
        audit=report,
        candidate=candidate,
        checks=tuple(checks),
        accepted=all(c.verdict == "passed" for c in checks)
        and report.best_full_upper_cny is not None,
    )
