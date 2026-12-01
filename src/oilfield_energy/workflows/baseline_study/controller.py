# pyright: strict
"""Independent stateful controllers over the same disclosed finite path family."""

from hashlib import sha256

from oilfield_energy.modules.resources.api import point_box, tube_contains
from oilfield_energy.workflows.cluster_execution.api import (
    TerminalCertificateCache,
    certify_cluster_physical_step,
)

from .budget import Budget
from .contracts import (
    CandidateProposal,
    Commands,
    DeadlineProof,
    DeadlineTask,
    Decision,
    Frame,
    Method,
    StudyInput,
)
from .contracts_paths import (
    TrialPath as ClusterContinuation,
)
from .contracts_paths import (
    path_box_at as cluster_continuation_box_at,
)
from .library import (
    COMMAND_MATCH_TOLERANCE,
    TerminalCostSteps,
    command_at,
    command_distance,
    common_library,
    task_proofs,
)
from .ports import CandidateProvider, LibraryOptimizer, PathBuilder


class LibraryController:
    def __init__(
        self,
        study: StudyInput,
        method: Method,
        optimizer: LibraryOptimizer,
        candidate: CandidateProvider,
        *,
        path_builder: PathBuilder | None = None,
    ) -> None:
        self.study = study
        self.method: Method = method
        self.optimizer, self.candidate = optimizer, candidate
        self.path_builder = path_builder
        self.retained: ClusterContinuation | None = None
        self.proven_tasks: tuple[DeadlineTask, ...] = ()
        self.proofs: tuple[DeadlineProof, ...] = ()
        # Each method pays its own first certification cost; no cache is global
        # or persisted. Only immutable-domain calculations survive a decision.
        self.terminal_verifier = TerminalCertificateCache()
        self.terminal_steps = TerminalCostSteps(study)

    def adopt_delayed(
        self, frame: Frame, decision: Decision, original_tasks: tuple[DeadlineTask, ...]
    ) -> bool:
        """Admit an owned asynchronous result only at its actual control node.

        The original computed decision remains separately recorded. No action
        from its elapsed prefix is replayed, and no newly released obligation is
        silently treated as proved. A caller must independently enforce budget,
        input/source identity and worker ownership before invoking this method.
        """
        path = decision.path
        if (
            decision.method != self.method
            or decision.minute > frame.minute
            or decision.source not in ("economic", "corrected")
            or path is None
            or path.context_id != self.study.domain.context_id
        ):
            return False
        if self.method != "B2-common" and any(task not in original_tasks for task in frame.tasks):
            return False
        proofs = {p.task_id: p for p in decision.deadline_proofs}
        if self.method != "B2-common" and any(
            task.task_id not in proofs or proofs[task.task_id].verdict != "passed"
            for task in frame.tasks
        ):
            return False
        try:
            expected = cluster_continuation_box_at(path, frame.minute)
            if not all(tube_contains(b, s) for b, s in zip(expected, frame.states, strict=True)):
                return False
        except ValueError:
            return False
        self.retained, self.proven_tasks, self.proofs = (
            path,
            original_tasks,
            decision.deadline_proofs,
        )
        return True

    def initialize(self, frame: Frame) -> float:
        """Equal initialization opportunity; search time is logged separately."""
        budget = Budget(self.study.settings.initialization_budget_seconds)
        try:
            options = common_library(
                self.study,
                frame,
                self.method,
                budget,
                path_builder=self.path_builder,
                terminal_verifier=self.terminal_verifier,
                terminal_steps=self.terminal_steps,
            )
            allowed = tuple(
                all(p.verdict == "passed" for p in (*o.basic, *o.full)) for o in options
            )
            selected = self.optimizer(
                tuple(o.objective_upper_cny for o in options), allowed, budget.remaining
            )
            budget.check()
            if selected.index is not None:
                if not 0 <= selected.index < len(options) or not allowed[selected.index]:
                    raise ValueError("invalid initialization selection")
                self.retained = options[selected.index].path
                self.proven_tasks = frame.tasks
                self.proofs = (
                    *options[selected.index].basic,
                    *options[selected.index].full,
                )
        except TimeoutError:
            pass
        return budget.elapsed

    def decide(
        self,
        frame: Frame,
        *,
        planning_available: bool = True,
        candidate_available: bool = True,
        force_timeout: bool = False,
        adverse_command: Commands | None = None,
        adverse_search: bool = False,
    ) -> Decision:
        budget = Budget(self.study.settings.decision_budget_seconds)
        identity = sha256(
            (
                self.study.domain.context_id + repr(self.study.prefixes) + frame.model_dump_json()
            ).encode()
        ).hexdigest()
        count = 0
        generated: CandidateProposal | None = None
        reason = "economic planning unavailable"
        try:
            if planning_available:
                # Common candidate enrichment is available to every method, and
                # its computation belongs to every method's end-to-end budget.
                if force_timeout:
                    raise TimeoutError("injected decision timeout; not measured realtime latency")
                if adverse_search:
                    from .adverse import find_adverse_candidate

                    adverse_command = find_adverse_candidate(self.study, frame, budget)
                    if adverse_command is None:
                        raise ValueError(
                            "no physical candidate with unproven deadline continuation found; adverse injection not exercised"
                        )
                if adverse_command is not None:
                    certify_cluster_physical_step(
                        self.study.domain,
                        tuple(point_box(s) for s in frame.states),
                        adverse_command,
                        frame.minute,
                    )
                    generated = CandidateProposal(
                        commands=adverse_command,
                        source="declared-adverse-physical-candidate",
                        frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
                        configuration_sha256=self.study.candidate_configuration_sha256,
                    )
                elif not candidate_available:
                    generated = CandidateProposal(
                        commands=None,
                        source="candidate-service-unavailable",
                        reason="injected candidate-only outage",
                        frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
                        configuration_sha256=self.study.candidate_configuration_sha256,
                    )
                else:
                    generated = self.candidate(frame, budget.remaining)
                budget.check()
                if (
                    generated.frame_sha256
                    and generated.frame_sha256
                    != sha256(frame.model_dump_json().encode()).hexdigest()
                ):
                    raise ValueError("candidate belongs to a different observed state")
                if (
                    self.study.candidate_configuration_sha256
                    and generated.configuration_sha256 != self.study.candidate_configuration_sha256
                ):
                    raise ValueError("candidate configuration differs from frozen study")
                proposal = generated.commands
                identity = sha256((identity + repr(proposal)).encode()).hexdigest()
                if proposal is None and self.method in ("P-common", "B2-common"):
                    raise ValueError("candidate unavailable: " + generated.reason)
                options = common_library(
                    self.study,
                    frame,
                    self.method,
                    budget,
                    proposal=proposal,
                    require_first=proposal if self.method == "P-common" else None,
                    path_builder=self.path_builder,
                    terminal_verifier=self.terminal_verifier,
                    terminal_steps=self.terminal_steps,
                )
                count = len(options)
                allowed = tuple(
                    all(p.verdict == "passed" for p in (*o.basic, *o.full)) for o in options
                )
                costs = tuple(o.objective_upper_cny for o in options)
                if proposal is not None and self.method in ("P-common", "B2-common"):
                    distances = tuple(
                        command_distance(command_at(self.study, o.path, frame.minute), proposal)
                        for o in options
                    )
                    if self.method == "P-common":
                        allowed = tuple(
                            ok and distance <= COMMAND_MATCH_TOLERANCE
                            for ok, distance in zip(allowed, distances, strict=True)
                        )
                    else:
                        # Lexicographic closest candidate, then robust economic surrogate.
                        minimum = min(
                            (d for d, ok in zip(distances, allowed, strict=True) if ok),
                            default=float("inf"),
                        )
                        allowed = tuple(
                            ok and d <= minimum + 1e-12
                            for ok, d in zip(allowed, distances, strict=True)
                        )
                elif self.method in ("P-common", "B2-common") and proposal is None:
                    allowed = tuple(False for _ in options)
                budget.check()
                selected = self.optimizer(costs, allowed, budget.remaining)
                budget.check()
                if selected.index is not None:
                    if not 0 <= selected.index < len(options) or not allowed[selected.index]:
                        raise ValueError("solver selected an unapproved library member")
                    path = options[selected.index].path
                    self.retained = path
                    self.proven_tasks = frame.tasks
                    self.proofs = (
                        *options[selected.index].basic,
                        *options[selected.index].full,
                    )
                    command = command_at(self.study, path, frame.minute)
                    return Decision(
                        method=self.method,
                        minute=frame.minute,
                        command=command,
                        source="corrected"
                        if self.method == "B2-common"
                        and proposal is not None
                        and command != proposal
                        else "economic",
                        path=path,
                        selection=selected,
                        elapsed_seconds=budget.elapsed,
                        library_id=identity,
                        options_built=count,
                        deadline_proofs=self.proofs,
                        candidate=generated,
                    )
                reason = selected.status
        except (TimeoutError, ValueError) as exc:
            reason = str(exc)
        # Saved evidence is not destroyed by an unsuccessful new search.
        # Revalidation has its own recorded cost, but never resets the decision budget.
        if self.retained is not None:
            try:
                new_tasks = tuple(t for t in frame.tasks if t not in self.proven_tasks)
                old_box = cluster_continuation_box_at(self.retained, frame.minute)
                membership = all(
                    tube_contains(b, s) for b, s in zip(old_box, frame.states, strict=True)
                )
                if membership:
                    # A new external obligation cannot revoke an existing path
                    # witness. Only positive new evidence enlarges its guarantee.
                    new_proofs: tuple[DeadlineProof, ...] = ()
                    if new_tasks and self.method != "B2-common":
                        try:
                            new_proofs = task_proofs(
                                self.study,
                                self.retained,
                                new_tasks,
                                self.method,
                                budget,
                                terminal_verifier=self.terminal_verifier,
                            )
                        except TimeoutError as exc:
                            new_proofs = tuple(
                                DeadlineProof(task_id=t.task_id, verdict="unknown", reason=str(exc))
                                for t in new_tasks
                            )
                    admitted = tuple(p for p in new_proofs if p.verdict == "passed")
                    pending = tuple(p for p in new_proofs if p.verdict != "passed")
                    admitted_ids = {p.task_id for p in admitted}
                    self.proofs = (*self.proofs, *admitted)
                    self.proven_tasks = tuple(
                        dict.fromkeys(
                            (
                                *self.proven_tasks,
                                *(t for t in new_tasks if t.task_id in admitted_ids),
                            )
                        )
                    )
                    path = self.retained
                    return Decision(
                        method=self.method,
                        minute=frame.minute,
                        command=command_at(self.study, path, frame.minute),
                        path=path,
                        source="backup"
                        if frame.minute < path.start_minute + len(path.commands)
                        else "terminal",
                        elapsed_seconds=budget.elapsed,
                        library_id=identity,
                        options_built=count,
                        reason=reason
                        + ("; new tasks unproven; retained original guarantees" if pending else ""),
                        deadline_proofs=(*self.proofs, *pending),
                        candidate=generated,
                    )
            except (ValueError, TimeoutError) as exc:
                reason += "; retained: " + str(exc)
        return Decision(
            method=self.method,
            minute=frame.minute,
            command=None,
            source="emergency",
            elapsed_seconds=budget.elapsed,
            library_id=identity,
            options_built=count,
            reason=reason,
            candidate=generated,
        )
