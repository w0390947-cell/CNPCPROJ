# pyright: strict
"""Recheck the retained candidate prefix and common object, without replacing actions."""

from oilfield_energy.workflows.baseline_study.contracts import (
    Commands,
    Frame,
    StudyInput,
)

from .contracts import DLRACRequest, DLRACResult, ProjectionAttempt
from .projection import project_reference
from .runner import execute_dlr_ac


def replay_dlr_ac(study: StudyInput, result: DLRACResult) -> int:
    if len(result.steps) != len(study.observations):
        raise ValueError("L1 replay step axis differs")

    def recorded_projection(
        current: StudyInput,
        frame: Frame,
        baseline: Commands,
        reference: tuple[float, ...],
        request: DLRACRequest,
        requested: float | None,
        floors: tuple[float, ...],
        goals: tuple[float, ...],
    ) -> tuple[tuple[ProjectionAttempt, ...], int | None, bool, float]:
        saved = result.steps[frame.minute]
        if len(saved.attempts) > request.max_candidates:
            raise ValueError("retained prefix exceeds declared candidate cap")
        if (
            saved.exhausted
            and len(saved.attempts) < request.max_candidates
            and saved.elapsed_seconds < request.projection_budget_seconds
        ):
            raise ValueError("candidate exhaustion lacks count/time evidence")
        if saved.attempts:
            replay_request = request.model_copy(
                update={
                    "projection_budget_seconds": max(
                        3600.0, request.projection_budget_seconds
                    ),
                    "max_candidates": len(saved.attempts)
                    if saved.exhausted
                    else request.max_candidates,
                }
            )
            attempts, selected, exhausted, _ = project_reference(
                current,
                frame,
                baseline,
                reference,
                replay_request,
                requested,
                floors,
                goals,
            )
            if attempts != saved.attempts or selected != saved.selected_index:
                raise ValueError("L1 candidate prefix or selected allocation differs")
            if not saved.exhausted and exhausted:
                raise ValueError("L1 claimed complete search cannot be reproduced")
        elif saved.selected_index is not None or not saved.exhausted:
            raise ValueError("empty search must preserve an exhausted emergency result")
        return (
            saved.attempts,
            saved.selected_index,
            saved.exhausted,
            saved.elapsed_seconds,
        )

    replayed = execute_dlr_ac(study, result.request, recorded_projection)
    if replayed != result:
        raise ValueError(
            "L1 physical trajectory, reference, baseline, return or summary differs"
        )
    return len(result.steps)
