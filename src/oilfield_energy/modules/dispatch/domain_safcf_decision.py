# pyright: strict
"""Exact breakpoint minimization of the declared scalar SAFCF adaptation.

No numerical optimizer or hidden terminal correction is needed: the objective
is piecewise linear on one bounded energy interval. Endpoints and all breakpoints
contain an optimum. This is not a network or multi-storage SAFCF replication.
"""

from .contracts_safcf import SAFCFDecisionInput, SAFCFDecision
from .domain_safcf import synthesized_future_cost


def safcf_scalar_decision(request: SAFCFDecisionInput) -> SAFCFDecision:
    if not request.online_cuts:
        raise ValueError(
            "declared online cuts required, including for offline-only ablation"
        )
    low = max(
        request.next_lower_mwh,
        request.energy_mwh
        - request.discharge_limit_mw * request.step_hours / request.eta_discharge,
    )
    high = min(
        request.next_upper_mwh,
        request.energy_mwh
        + request.charge_limit_mw * request.step_hours * request.eta_charge,
    )
    if low > high:
        return SAFCFDecision(
            status="infeasible",
            reason="soft boundary and one-period physical energy reach do not intersect",
        )
    if low < request.offline.knots_mwh[0] or high > request.offline.knots_mwh[-1]:
        raise ValueError(
            "offline value-function support must cover the entire reachable decision interval"
        )
    candidates = {low, high}
    candidates.update(
        x for x in (request.energy_mwh, *request.offline.knots_mwh) if low <= x <= high
    )
    for i, a in enumerate(request.online_cuts):
        for b in request.online_cuts[i + 1 :]:
            slope = a.slope_cny_per_mwh - b.slope_cny_per_mwh
            if slope:
                x = (b.intercept_cny - a.intercept_cny) / slope
                if low <= x <= high:
                    candidates.add(x)

    def costs(energy: float) -> tuple[float, float, float]:
        delta = energy - request.energy_mwh
        grid_energy = (
            delta / request.eta_charge if delta >= 0 else delta * request.eta_discharge
        )
        immediate = grid_energy * request.observed_price_cny_per_mwh
        future = synthesized_future_cost(
            energy, request.online_cuts, request.offline, request.offline_weight
        )
        return immediate + future, immediate, future

    # A reproducible neutral tie-break does not add an undisclosed SOC penalty.
    energy = min(
        candidates, key=lambda x: (costs(x)[0], abs(x - request.energy_mwh), x)
    )
    objective, immediate, future = costs(energy)
    delta = energy - request.energy_mwh
    output = (
        -(delta / request.eta_charge if delta >= 0 else delta * request.eta_discharge)
        / request.step_hours
    )
    return SAFCFDecision(
        status="optimal",
        next_energy_mwh=energy,
        storage_output_mw=output,
        immediate_cost_cny=immediate,
        future_cost_cny=future,
        objective_cny=objective,
    )
