"""Construct a numerical controller inside an owned asynchronous worker."""

import argparse
import json
import os
from collections.abc import Sequence
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from time import perf_counter, sleep

from oilfield_energy.runtime.parallel import run_single_threaded
from oilfield_energy.runtime.process_usage import own_process_usage
from oilfield_energy.workflows.baseline_study.api import LibraryController
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    Decision,
    Frame,
    Selection,
)
from oilfield_energy.workflows.paper_realtime.contracts import DecisionJob

from .adapters.baseline_inputs import recipe_case
from .adapters.baseline_optimizer import select_library
from .adapters.baseline_planner import HierarchicalCandidate, candidate_for_study
from .adapters.baseline_planner_contracts import PackagedStudyRecipe


class DecisionSession:
    """One run/method owns any cached convex solver state; proofs never cached here."""

    def __init__(self, recipe: PackagedStudyRecipe | None, warm: bool = False):
        self.recipe, self.warm = recipe, warm
        self.candidate: HierarchicalCandidate | None = None
        self.identity: tuple[str, str] | None = None
        self.measurements: dict[str, object] = {}
        self.jobs = 0
        self.directory: Path | None = None

    def stage(self, name: str) -> None:
        if self.directory is not None:
            pending = self.directory / "progress.pending"
            pending.write_text(
                json.dumps({"stage": name, "process_id": os.getpid()}), encoding="utf-8"
            )
            pending.replace(self.directory / "progress.json")

    def solve(self, job: DecisionJob) -> Decision:
        started = perf_counter()
        self.stage("setup")
        identity = (
            sha256(job.study.model_dump_json().encode()).hexdigest(),
            job.method,
        )
        if self.identity is not None and self.identity != identity:
            raise ValueError(
                "resident numerical session cannot cross run/method identities"
            )
        self.identity = identity
        if self.recipe is not None:
            if self.candidate is None or not self.warm:
                self.candidate = candidate_for_study(
                    recipe_case(self.recipe), self.recipe.planner, job.study
                )
                self.candidate.stage_observer = self.stage
                if self.warm:
                    self.candidate.enable_numerical_reuse()
            if job.captured_reference is not None:
                self.candidate.restore_reference(job.captured_reference)
        elif (
            job.study.candidate_configuration_sha256
            or job.captured_reference is not None
        ):
            raise ValueError("frozen production planner requires its recipe")
        if self.candidate is not None:
            self.candidate.begin_numerical_job()
            self.candidate.stage_seconds = {}
        setup = perf_counter() - started
        before = (
            self.candidate.numerical_reuse_counts() if self.candidate else (0, 0, 0)
        )
        candidate_seconds = 0.0
        selection_seconds = 0.0

        def provide(frame: Frame, seconds: float) -> CandidateProposal:
            nonlocal candidate_seconds
            self.stage("numerical_candidate")
            begin = perf_counter()
            try:
                if self.candidate:
                    return self.candidate(frame, seconds)
                return CandidateProposal(
                    commands=job.study.prefixes[0][0]
                    if job.study.prefixes[0]
                    else job.study.terminal,
                    source="explicit-first-prefix",
                    frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
                )
            finally:
                candidate_seconds += perf_counter() - begin
                self.stage("control_and_evidence")

        def select(
            costs: tuple[float, ...], allowed: tuple[bool, ...], seconds: float
        ) -> Selection:
            nonlocal selection_seconds
            self.stage("library_selection")
            begin = perf_counter()
            try:
                return select_library(costs, allowed, seconds)
            finally:
                selection_seconds += perf_counter() - begin

        study = job.study.model_copy(
            update={
                "settings": job.study.settings.model_copy(
                    update={"decision_budget_seconds": max(1e-9, job.budget - setup)}
                )
            }
        )
        controller = LibraryController(study, job.method, select, provide)
        controller.retained, controller.proven_tasks, controller.proofs = (
            job.retained,
            job.proven_tasks,
            job.proofs,
        )
        faults = tuple(
            f for f in study.faults if f.start_minute <= job.frame.minute < f.end_minute
        )
        decision = controller.decide(
            job.frame,
            candidate_available=not any(
                f.kind == "candidate_unavailable" for f in faults
            ),
            force_timeout=any(f.kind == "decision_timeout" for f in faults),
            adverse_command=next(
                (f.commands for f in faults if f.kind == "adverse_candidate"), None
            ),
            adverse_search=any(
                f.kind == "adverse_candidate" and f.commands is None for f in faults
            ),
        )
        after = self.candidate.numerical_reuse_counts() if self.candidate else (0, 0, 0)
        self.measurements = {
            "candidate_stages_seconds": self.candidate.stage_seconds
            if self.candidate
            else {},
            "setup_seconds": setup,
            "candidate_seconds": candidate_seconds,
            "selection_seconds": selection_seconds,
            "control_and_evidence_seconds": max(
                0, decision.elapsed_seconds - candidate_seconds - selection_seconds
            ),
            "solve_job_seconds": perf_counter() - started,
            "workspace_builds": after[0] - before[0],
            "workspace_reuses": after[1] - before[1],
            "cross_job_workspace_reuses": after[2] - before[2],
            "prior_jobs_in_process": self.jobs,
            "numerical_state_policy": "convex-model-and-solver-workspace; ADMM duals and certificates reset"
            if self.warm
            else "fresh-models-per-job",
            "numerical_reuse_exercised": self.jobs > 0 and after[2] > before[2],
        }
        if (
            decision.candidate is not None
            and decision.candidate.source == "hierarchical-admm-strict-ac-v1"
            and decision.candidate.commands is None
        ):
            self.candidate = None
            self.measurements["numerical_cache_invalidated"] = True
        self.jobs += 1
        return decision


def solve_job(job: DecisionJob, recipe: PackagedStudyRecipe | None) -> Decision:
    return DecisionSession(recipe).solve(job)


def execute(session: Path, solver: DecisionSession, launch: str) -> None:
    job = DecisionJob.model_validate_json((session / "job.json").read_bytes())
    solver.directory = session
    decision = run_single_threaded(lambda: solver.solve(job))
    solver.stage("serialization")
    started = perf_counter()
    temporary = session / "decision.pending"
    with temporary.open("x", encoding="utf-8") as stream:
        stream.write(decision.model_dump_json())
    usage = asdict(own_process_usage())
    usage.update(
        worker_launch=launch,
        process_id=os.getpid(),
        captured_reference_supplied=job.captured_reference is not None,
        numerical_threads=1,
        worker_processes=1,
        serialization_seconds=perf_counter() - started,
        **solver.measurements,
    )
    resources = session / "resources.pending"
    with resources.open("x", encoding="utf-8") as stream:
        json.dump(usage, stream, indent=2, allow_nan=False)
    resources.replace(session / "resources.json")
    temporary.replace(session / "decision.json")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("--reference", action="store_true")
    parser.add_argument("--resident", choices=("resident_cold", "resident_warm"))
    args = parser.parse_args(argv)
    session: Path = args.session
    recipe_file = session / "recipe.json"
    recipe = (
        PackagedStudyRecipe.model_validate_json(recipe_file.read_bytes())
        if recipe_file.exists()
        else None
    )
    if args.reference:
        if recipe is None:
            raise ValueError("reference benchmark requires a frozen recipe")
        from .adapters.reference_computation import ReferenceSession

        reference = ReferenceSession(recipe, warm=args.resident == "resident_warm")

        def execute_job(directory: Path, launch: str) -> None:
            reference.execute(directory, launch)
    else:
        solver = DecisionSession(recipe, warm=args.resident == "resident_warm")

        def execute_job(directory: Path, launch: str) -> None:
            execute(directory, solver, launch)

    if not args.resident:
        execute_job(session, "cold_process")
        return
    (session / "ready").write_text(str(os.getpid()), encoding="ascii")
    inbox = session / "request.json"
    while True:
        if not inbox.exists():
            sleep(0.01)
            continue
        try:
            payload = inbox.read_bytes()
            inbox.unlink()
        except (FileNotFoundError, PermissionError):
            # Atomic rename publication can have a transient Windows sharing lock.
            # No numerical job starts twice; the parent owns the real deadline.
            sleep(0.01)
            continue
        name = json.loads(payload)["job"]
        if not isinstance(name, str) or not name.isdigit():
            raise ValueError("invalid resident job identity")
        execute_job(session.parent / name, args.resident)
