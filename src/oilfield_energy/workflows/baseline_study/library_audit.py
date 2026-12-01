# pyright: strict
"""Common-state audit of every supplied prefix, including unknown/skipped ones."""

from collections.abc import Callable
from hashlib import sha256
from math import isfinite
from time import perf_counter

from oilfield_energy.workflows.cluster_execution.api import TerminalCertificateCache

from .budget import Budget
from .contracts import Frame, LibraryAudit, PrefixAudit, StudyInput
from .library import TerminalCostSteps, build_path, objective_bound, task_proofs
from .prefix_grid import prefixes_digest


def audit_library(
    study: StudyInput,
    frame: Frame,
    *,
    seconds: float,
    clock: Callable[[], float] = perf_counter,
) -> LibraryAudit:
    """No candidate search, method ranking, or continuous coverage claim.

    Uses the frozen explicit prefixes only. Complete control decisions still
    include candidate enrichment, candidate adoption and each method's backup.
    """
    if not isfinite(seconds) or seconds <= 0:
        raise ValueError("audit budget must be finite and positive")
    if study.settings.version != "deadline-full-call-study-v3":
        raise ValueError("v1/v2 inputs require their archived implementation")
    budget = Budget(seconds, clock)
    prefixes = tuple(dict.fromkeys(study.prefixes))
    entries: list[PrefixAudit] = []
    exhausted = False
    terminal_verifier = TerminalCertificateCache()
    terminal_steps = TerminalCostSteps(study)
    for prefix in prefixes:
        row = PrefixAudit(prefix_id=prefixes_digest((prefix,)), prefix=prefix)
        if exhausted:
            entries.append(
                row.model_copy(update={"reason": "audit budget exhausted before this prefix"})
            )
            continue
        stage = "physical"
        try:
            budget.check()
            path = build_path(study, frame, prefix, terminal_verifier=terminal_verifier)
            cost = objective_bound(study, path, terminal_steps=terminal_steps)
            budget.check()
            row = row.model_copy(
                update={"physical": "passed", "path": path, "objective_upper_cny": cost}
            )
            stage = "basic_tasks"
            basic = task_proofs(
                study,
                path,
                frame.tasks,
                "B1-common",
                budget,
                terminal_verifier=terminal_verifier,
            )
            budget.check()
            row = row.model_copy(
                update={
                    "basic_tasks": "passed"
                    if all(p.verdict == "passed" for p in basic)
                    else "unknown",
                    "basic_proofs": basic,
                }
            )
            stage = "full_tasks"
            full = task_proofs(
                study,
                path,
                frame.tasks,
                "B3-common",
                budget,
                terminal_verifier=terminal_verifier,
            )
            budget.check()
            row = row.model_copy(
                update={
                    "full_tasks": "passed"
                    if all(p.verdict == "passed" for p in full)
                    else "unknown",
                    "full_proofs": full,
                }
            )
        except TimeoutError as exc:
            exhausted = True
            row = row.model_copy(update={stage: "unknown", "reason": str(exc)})
        except ValueError as exc:
            row = row.model_copy(update={stage: "unknown", "reason": str(exc)})
        entries.append(row)

    def best(kind: str) -> float | None:
        values = [
            row.objective_upper_cny
            for row in entries
            if row.objective_upper_cny is not None
            and row.physical == "passed"
            and (
                kind == "physical"
                or (kind == "basic" and row.basic_tasks == "passed")
                or (kind == "full" and row.full_tasks == "passed")
            )
        ]
        return min(values, default=None)

    return LibraryAudit(
        input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
        frame=frame,
        frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
        prefixes_sha256=prefixes_digest(prefixes),
        budget_seconds=seconds,
        elapsed_seconds=budget.elapsed,
        exhausted=exhausted,
        entries=tuple(entries),
        best_physical_upper_cny=best("physical"),
        best_basic_upper_cny=best("basic"),
        best_full_upper_cny=best("full"),
    )
