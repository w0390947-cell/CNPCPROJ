"""Replay saved search prefixes and P continuation proofs without rerunning wall clocks."""

from hashlib import sha256

from oilfield_energy.modules.resources.api import point_box, tube_contains
from oilfield_energy.workflows.baseline_study.api import commands_match
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    Commands,
    Decision,
    Frame,
    StudyInput,
    TrialPath,
    TrialStep,
)
from oilfield_energy.workflows.cluster_execution.api import (
    certify_cluster_physical_step,
)

from .contracts_comparison import L1Request, L1Run, L1Step
from .contracts_dlr_ac import DLRACRequest, ProjectionAttempt
from .projection import project_reference
from .targets import storage_axis


def check_path(
    study: StudyInput,
    request: L1Request,
    frame: Frame,
    baseline: Commands,
    goals: tuple[float, ...],
    path: TrialPath,
) -> None:
    if (
        path.scope != "full"
        or path.context_id != study.domain.context_id
        or path.start_minute != frame.minute
        or path.initial != tuple(point_box(s) for s in frame.states)
    ):
        raise ValueError("L1 continuation origin differs")
    if (
        len(path.commands) != len(study.observations) - frame.minute
        or path.terminal_commands != baseline
    ):
        raise ValueError(
            "L1 continuation changes the original return deadline or baseline"
        )
    boxes = path.initial
    for offset, (command, saved) in enumerate(
        zip(path.commands, path.steps, strict=True)
    ):
        for region, u, base in zip(
            study.domain.regions, command, baseline, strict=True
        ):
            for j, r in enumerate(region.devices.resources):
                if (
                    r.kind != "storage"
                    and abs(u.p_mw[j] - base.p_mw[j])
                    > request.search.fixed_channel_tolerance_mw_mvar
                ) or (
                    r.kind != "svg"
                    and abs(u.q_mvar[j] - base.q_mvar[j])
                    > request.search.fixed_channel_tolerance_mw_mvar
                ):
                    raise ValueError("L1 path changes a frozen device channel")
        recomputed = TrialStep.model_validate(
            certify_cluster_physical_step(
                study.domain, boxes, command, frame.minute + offset
            ).model_dump()
        )
        if recomputed != saved:
            raise ValueError("L1 continuation physical certificate differs")
        boxes = recomputed.endpoints
    if boxes != path.terminal:
        raise ValueError("L1 continuation terminal boxes differ")
    for region, b, g in zip(study.domain.regions, boxes, goals, strict=True):
        i = storage_axis(region.devices)
        if (
            max(abs(b.energy_mwh.low - g), abs(b.energy_mwh.high - g))
            > request.search.return_tolerance_mwh
            or max(abs(b.p_mw[i].low), abs(b.p_mw[i].high))
            > request.search.stopped_tolerance_mw
        ):
            raise ValueError("L1 initial-energy stopped-state return unproven")
    digest = sha256(
        (
            request.model_dump_json()
            + repr(goals)
            + "".join(s.model_dump_json() for s in path.steps)
        ).encode()
    ).hexdigest()
    if digest != path.terminal_proof_digest:
        raise ValueError("L1 finite-return proof digest differs")


def replay_initial(
    study: StudyInput,
    request: L1Request,
    result: L1Run,
    frame: Frame,
    baseline: Commands,
    goals: tuple[float, ...],
) -> None:
    if result.method == "DLR-AC-directional-v1":
        if (
            result.initial_path is not None
            or result.initial_path_established is not None
            or result.initialization_seconds != 0
        ):
            raise ValueError("DLR must not carry a P initialization proof")
    else:
        if result.initial_path_established != (result.initial_path is not None):
            raise ValueError("P initialization flag differs from proof")
        if result.initial_path is not None:
            check_path(study, request, frame, baseline, goals, result.initial_path)


def replay_projection(
    study: StudyInput,
    frame: Frame,
    baseline: Commands,
    reference: tuple[float, ...],
    settings: DLRACRequest,
    requested: float | None,
    bounds: tuple[float, ...],
    goals: tuple[float, ...],
    saved: L1Step,
    *,
    reverse: bool,
    economic: bool,
) -> tuple[tuple[ProjectionAttempt, ...], int | None, bool, float]:
    if len(saved.attempts) > settings.max_candidates:
        raise ValueError("L1 candidate cap exceeded")
    if (
        saved.candidate_exhausted
        and len(saved.attempts) < settings.max_candidates
        and saved.candidate_seconds < settings.projection_budget_seconds
    ):
        raise ValueError("L1 exhaustion lacks count or time evidence")
    if saved.attempts:
        replay_settings = settings.model_copy(
            update={
                "projection_budget_seconds": max(
                    3600.0, settings.projection_budget_seconds
                ),
                "max_candidates": len(saved.attempts)
                if saved.candidate_exhausted
                else settings.max_candidates,
            }
        )
        attempts, selected, exhausted, _ = project_reference(
            study,
            frame,
            baseline,
            reference,
            replay_settings,
            requested,
            bounds,
            goals,
            reverse=reverse,
            economic=economic,
        )
        if (
            attempts != saved.attempts
            or selected != saved.selected_index
            or (exhausted and not saved.candidate_exhausted)
        ):
            raise ValueError("L1 candidate prefix or selected allocation differs")
    elif saved.selected_index is not None or not saved.candidate_exhausted:
        raise ValueError("L1 empty search must retain exhaustion")
    if not economic and saved.decision is not None:
        raise ValueError("DLR cannot carry a P decision")
    return (
        saved.attempts,
        saved.selected_index,
        saved.candidate_exhausted,
        saved.candidate_seconds,
    )


def replay_decision(
    study: StudyInput,
    request: L1Request,
    frame: Frame,
    baseline: Commands,
    goals: tuple[float, ...],
    retained: TrialPath | None,
    candidate: CandidateProposal,
    saved: L1Step,
) -> Decision:
    decision = saved.decision
    if (
        decision is None
        or decision.method != "P-common"
        or decision.minute != frame.minute
        or decision.elapsed_seconds < saved.candidate_seconds
    ):
        raise ValueError("P decision identity or timing differs")
    if decision.candidate is not None and decision.candidate != candidate:
        raise ValueError("P candidate differs from common AC search")
    if decision.source == "economic":
        if (
            decision.path is None
            or candidate.commands is None
            or decision.candidate != candidate
            or decision.command is None
            or not commands_match(decision.command, candidate.commands)
            or decision.path.commands[0] != decision.command
            or decision.elapsed_seconds > study.settings.decision_budget_seconds
        ):
            raise ValueError("P adopted action lacks a timely matching candidate")
        check_path(study, request, frame, baseline, goals, decision.path)
    elif decision.source == "backup":
        if retained is None or decision.path != retained:
            raise ValueError("P fallback changed the retained continuation")
        offset = frame.minute - retained.start_minute
        boxes = (
            retained.initial if offset == 0 else retained.steps[offset - 1].endpoints
        )
        if (
            offset < 0
            or offset >= len(retained.commands)
            or decision.command != retained.commands[offset]
            or not all(
                tube_contains(b, s) for b, s in zip(boxes, frame.states, strict=True)
            )
        ):
            raise ValueError("P fallback command or tube membership differs")
    elif decision.source == "emergency":
        if decision.command is not None or decision.path is not None:
            raise ValueError("P emergency falsely claims an adopted path")
    else:
        raise ValueError("unsupported source in finite-deadline L1 controller")
    return decision
