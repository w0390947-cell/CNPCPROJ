# pyright: strict
"""Explicit grid-recourse training adaptation, with train/test separation.

Unlike Hu's sampled-trajectory slope updates, this adapter trains every declared
energy cell against full recourse samples. The difference is part of its model
identifier and must not be reported as an exact replication of equations
(36)-(40): (38) estimates one-sided slopes and (39) updates them.
See docs/modeling/L2_E0_Mechanism_Verification.md for the E0 evidence boundary.
"""

from typing import Protocol

from .contracts_safcf import (
    FutureCostCut,
    PiecewiseFutureCost,
    RecourseEstimate,
    SAFCFTraining,
    StorageRecourse,
)


class RecourseOracle(Protocol):
    def __call__(
        self, request: StorageRecourse, energy_mwh: float
    ) -> RecourseEstimate: ...


def online_future_cuts(
    request: StorageRecourse, energies_mwh: tuple[float, ...], oracle: RecourseOracle
) -> tuple[FutureCostCut, ...]:
    if not energies_mwh:
        raise ValueError("online fitting requires declared energy sample locations")
    rows: list[FutureCostCut] = []
    for energy in energies_mwh:
        estimate = oracle(request, energy)
        if (
            estimate.status != "optimal"
            or estimate.cost_cny is None
            or estimate.marginal_cny_per_mwh is None
        ):
            raise ValueError("online future-cost fit has no valid recourse solution")
        rows.append(
            FutureCostCut(
                intercept_cny=estimate.cost_cny
                - estimate.marginal_cny_per_mwh * energy,
                slope_cny_per_mwh=estimate.marginal_cny_per_mwh,
            )
        )
    return tuple(rows)


def train_safcf_recourse(
    samples: tuple[tuple[int, StorageRecourse], ...],
    knots_mwh: tuple[float, ...],
    oracle: RecourseOracle,
) -> SAFCFTraining:
    seeds = tuple(seed for seed, _ in samples)
    if (
        not seeds
        or len(set(seeds)) != len(seeds)
        or any(not 20001 <= seed <= 20600 for seed in seeds)
    ):
        raise ValueError(
            "SAFCF training accepts unique reserved training seeds 20001–20600 only"
        )
    if len(knots_mwh) < 2 or tuple(sorted(set(knots_mwh))) != knots_mwh:
        raise ValueError("training requires an ordered energy grid")
    # A running sample mean corresponds to gamma_n=1/n; averaging convex
    # recourse functions preserves convexity without an undisclosed slope repair.
    costs = [0.0] * len(knots_mwh)
    for number, (_, request) in enumerate(samples, 1):
        for i, energy in enumerate(knots_mwh):
            estimate = oracle(request, energy)
            if estimate.status != "optimal" or estimate.cost_cny is None:
                raise ValueError(
                    "training sample infeasible/unknown; no silent deletion"
                )
            costs[i] += (estimate.cost_cny - costs[i]) / number
    return SAFCFTraining(
        seeds=seeds,
        future_cost=PiecewiseFutureCost(knots_mwh=knots_mwh, costs_cny=tuple(costs)),
        training_estimates=len(samples) * len(knots_mwh),
    )
