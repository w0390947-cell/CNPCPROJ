# pyright: strict
"""Hu §3.1/3.3/3.4 mechanics with explicit original/repair boundaries."""

from math import exp, isfinite, sqrt

from .contracts_safcf import EnergySoftBounds, FutureCostCut, PiecewiseFutureCost


def printed_safcf_slope_update(
    *,
    previous_energy_mwh: float,
    current_energy_mwh: float,
    cost_cny: float,
    plus_cost_cny: float,
    minus_cost_cny: float,
    interval_width_mwh: float,
    previous_slope_cny_per_mwh: float,
    learning_rate: float,
) -> tuple[float, float]:
    """Return (estimated, updated) slope for printed Hu equations (38)-(39).

    Diagnostic interpretation: Delta E is the positive partition width used in
    (35), and +/- means perturbing the sampled energy by that width. When energy
    did not decrease, the printed numerator is V(E-h)-V(E), WITHOUT negation.
    Consequently it is the negative of the conventional backward derivative.
    Retain this discrepancy; do not silently repair or feed this diagnostic into
    the convex PLF controller. Callers must provide three finite, feasible costs.
    This component is not a trajectory trainer. See L2_E0_Mechanism_Verification.
    """
    values = (
        previous_energy_mwh,
        current_energy_mwh,
        cost_cny,
        plus_cost_cny,
        minus_cost_cny,
        interval_width_mwh,
        previous_slope_cny_per_mwh,
        learning_rate,
    )
    if (
        not all(isfinite(x) for x in values)
        or interval_width_mwh <= 0
        or not 0 <= learning_rate <= 1
    ):
        raise ValueError("finite costs, positive partition width and rate in [0,1] required")
    neighbor = plus_cost_cny if current_energy_mwh < previous_energy_mwh else minus_cost_cny
    estimate = (neighbor - cost_cny) / interval_width_mwh
    updated = (1 - learning_rate) * previous_slope_cny_per_mwh + learning_rate * estimate
    if not isfinite(estimate) or not isfinite(updated):
        raise ValueError("printed slope arithmetic overflow")
    return estimate, updated


def original_soft_bounds(
    energy_min: float,
    energy_max: float,
    terminal_energy: float,
    planned_increments_mwh: tuple[float, ...],
) -> EnergySoftBounds:
    """Literal backward recurrence (11–20), using signed energy increments.

    Positive increment means energy added; this avoids silently resolving the
    article's power-sign/efficiency conventions. Terminal lower=upper=E0.
    """
    return _bounds(
        energy_min,
        energy_max,
        terminal_energy,
        tuple((d, d) for d in planned_increments_mwh),
        "hu-original-equations-v1",
    )


def reachable_soft_bounds(
    energy_min: float,
    energy_max: float,
    terminal_energy: float,
    admissible_increments_mwh: tuple[tuple[float, float], ...],
) -> EnergySoftBounds:
    """Explicit repair: backward reachable energy band with adjustable future power.

    Uses lower/upper admissible increments instead of a single planned increment.
    This is an adaptation, not a correction silently attributed to the authors.
    """
    return _bounds(
        energy_min,
        energy_max,
        terminal_energy,
        admissible_increments_mwh,
        "reachable-terminal-band-adapted-v1",
    )


def _bounds(
    energy_min: float,
    energy_max: float,
    target: float,
    increments: tuple[tuple[float, float], ...],
    model: str,
) -> EnergySoftBounds:
    if (
        not all(isfinite(x) for x in (energy_min, energy_max, target))
        or not energy_min <= target <= energy_max
        or energy_min >= energy_max
    ):
        raise ValueError("invalid terminal energy interval")
    lower, upper = [target], [target]
    for low, high in reversed(increments):
        if not isfinite(low) or not isfinite(high) or low > high:
            raise ValueError("invalid energy increment interval")
        lower.append(max(energy_min, lower[-1] - high))
        upper.append(min(energy_max, upper[-1] - low))
    lower.reverse()
    upper.reverse()
    return EnergySoftBounds.model_validate(
        dict(
            model=model,
            lower_mwh=tuple(lower),
            upper_mwh=tuple(upper),
            degenerate_nodes=tuple(
                i for i, (a, b) in enumerate(zip(lower, upper, strict=True)) if abs(a - b) <= 1e-12
            ),
            infeasible_nodes=tuple(
                i for i, (a, b) in enumerate(zip(lower, upper, strict=True)) if a > b
            ),
        )
    )


def future_cost_cuts(cost: PiecewiseFutureCost) -> tuple[FutureCostCut, ...]:
    return tuple(
        FutureCostCut(slope_cny_per_mwh=(b - a) / (v - u), intercept_cny=a - u * (b - a) / (v - u))
        for a, b, u, v in zip(
            cost.costs_cny[:-1],
            cost.costs_cny[1:],
            cost.knots_mwh[:-1],
            cost.knots_mwh[1:],
            strict=True,
        )
    )


def synthesized_future_cost(
    energy_mwh: float,
    online: tuple[FutureCostCut, ...],
    offline: PiecewiseFutureCost,
    offline_weight: float,
) -> float:
    if (
        not online
        or not isfinite(energy_mwh)
        or not 0 <= offline_weight <= 1
        or not offline.knots_mwh[0] <= energy_mwh <= offline.knots_mwh[-1]
    ):
        raise ValueError("SAFCF requires declared cuts, weight and supported energy")
    on = max(c.intercept_cny + c.slope_cny_per_mwh * energy_mwh for c in online)
    off = max(c.intercept_cny + c.slope_cny_per_mwh * energy_mwh for c in future_cost_cuts(offline))
    return (1 - offline_weight) * on + offline_weight * off


def observed_scenario_weights(
    observed: tuple[float, ...],
    scenarios: tuple[tuple[float, ...], ...],
    temperature: float,
) -> tuple[float, ...]:
    """Equations 43–45; caller provides only already observed window positions."""
    if (
        not observed
        or not scenarios
        or not isfinite(temperature)
        or temperature <= 0
        or any(len(s) != len(observed) for s in scenarios)
        or not all(isfinite(x) for row in (observed, *scenarios) for x in row)
    ):
        raise ValueError("finite aligned observed windows and positive temperature required")
    distances = tuple(
        sqrt(sum((a - b) ** 2 for a, b in zip(observed, s, strict=True))) for s in scenarios
    )
    shift = min(distances)
    weights = tuple(exp(-(d - shift) / temperature) for d in distances)
    total = sum(weights)
    return tuple(w / total for w in weights)
