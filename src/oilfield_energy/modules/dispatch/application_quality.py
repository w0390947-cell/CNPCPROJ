"""Bounded retries for budget-limited optimization, without changing its objective."""

from collections.abc import Callable, Sequence
from typing import TypeVar

from .contracts import (
    PURCHASE_ENERGY_TOLERANCE_MWH,
    ComputationQualityPolicy,
    OptimizationAttempt,
    OptimizationQuality,
)

T = TypeVar("T")


def purchased_energy_choice(scores: Sequence[tuple[float, float | None, int]]) -> int:
    """Among options within the numerical tolerance of minimum MWh, prefer lower cost."""
    minimum = min(energy for energy, _, _ in scores)

    def rank(score: tuple[float, float | None, int]) -> tuple[bool, float, int]:
        energy, cost, index = score
        # With no cost to compare, use the primary objective within the eligible set.
        return (True, energy, index) if cost is None else (False, cost, index)

    return min(
        (score for score in scores if score[0] <= minimum + PURCHASE_ENERGY_TOLERANCE_MWH),
        key=rank,
    )[2]


def solve_for_quality(
    solve: Callable[[float], tuple[T, OptimizationAttempt]],
    policy: ComputationQualityPolicy,
) -> tuple[T, OptimizationQuality]:
    """Retry only time exhaustion; retain a feasible candidate if a later run fails.

    Each call is an independent solve with the same model/precision. ADMM uses
    continuation instead. Exceptions (including cancellation) propagate unchanged.
    """
    attempts: list[OptimizationAttempt] = []
    selected: tuple[T, int] | None = None
    status = "stopped"
    energy_choices: list[tuple[float, float | None, int]] = []
    energy_values: dict[int, T] = {}
    for seconds in policy.solve_seconds:
        value, observation = solve(seconds)
        if observation.budget_seconds != seconds:
            raise ValueError("solver evidence does not match the requested budget")
        attempts.append(observation)
        prior = attempts[selected[1] - 1] if selected is not None else None
        if selected is None or (
            observation.feasible
            and (
                prior is None
                or not prior.feasible
                or (
                    observation.objective_cny is not None
                    and (
                        prior.objective_cny is None
                        or (
                            observation.model_digest == prior.model_digest
                            and observation.objective_cny < prior.objective_cny
                        )
                    )
                )
            )
        ):
            selected = value, len(attempts)
        if observation.feasible and observation.forecast_purchased_mwh is not None:
            index = len(attempts)
            energy_choices.append((observation.forecast_purchased_mwh, observation.objective_cny, index))
            energy_values[index] = value
        if energy_choices:
            index = purchased_energy_choice(energy_choices)
            selected = energy_values[index], index
        if (
            observation.feasible
            and observation.relative_gap is not None
            and observation.relative_gap <= policy.relative_gap
            and observation.solver_status in {"optimal", "gaplimit", "timelimit"}
        ):
            if not energy_choices:
                selected = value, len(attempts)
            kept = attempts[selected[1] - 1]
            status = "satisfied" if kept.relative_gap is not None and kept.relative_gap <= policy.relative_gap else "stopped"
            break
        if observation.solver_status == "infeasible" and not observation.budget_exhausted:
            status = "stopped" if prior is not None and prior.feasible else "infeasible"
            break
        if observation.solver_status != "timelimit" and not observation.budget_exhausted:
            status = "stopped"
            break
        status = "budget_exhausted"
    assert selected is not None
    return selected[0], OptimizationQuality(
        status=status,
        target_relative_gap=policy.relative_gap,
        attempts=tuple(attempts),
        selected_attempt=selected[1],
    )
