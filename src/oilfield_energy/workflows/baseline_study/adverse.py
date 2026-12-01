# pyright: strict
"""Declared E4 search: physical first step, unproven subsequent full deadline."""

from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.cluster_execution.api import (
    certify_cluster_physical_step,
)
from .budget import Budget
from .contracts import StudyInput, Frame, Commands
from .contracts import CandidateProposal
from hashlib import sha256
from .library import build_path, task_proofs


def find_adverse_candidate(
    study: StudyInput, frame: Frame, budget: Budget
) -> Commands | None:
    for fraction in (1.0, 0.75, 0.5, 0.25, 0.0):
        budget.check()
        commands = tuple(
            TubeCommand(
                p_mw=tuple(
                    fraction * x.p.high if x.kind == "storage" else p
                    for x, p in zip(r.devices.resources, s.p_mw, strict=True)
                ),
                q_mvar=s.q_mvar,
            )
            for r, s in zip(study.domain.regions, frame.states, strict=True)
        )
        try:
            certify_cluster_physical_step(
                study.domain,
                tuple(point_box(s) for s in frame.states),
                commands,
                frame.minute,
            )
        except ValueError:
            continue
        try:
            path = build_path(study, frame, (commands,))
            proofs = task_proofs(study, path, frame.tasks, "B3-common", budget)
            if all(p.verdict == "passed" for p in proofs):
                continue
        except ValueError:
            pass
        return commands
    return None


def adverse_proposal(
    study: StudyInput, frame: Frame, seconds: float
) -> CandidateProposal:
    command = find_adverse_candidate(study, frame, Budget(seconds))
    return CandidateProposal(
        commands=command,
        source="declared-adverse-physical-candidate",
        frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
        configuration_sha256=study.candidate_configuration_sha256,
        reason="physical candidate with unproven deadline continuation"
        if command is not None
        else "adverse injection not exercised: no such candidate found",
    )
