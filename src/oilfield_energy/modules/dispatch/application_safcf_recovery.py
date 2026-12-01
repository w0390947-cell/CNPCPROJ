# pyright: strict
"""Causal scalar recovery adaptation, not an original-method reproduction.

Both offline training and online recourse use the reachable-band adaptation.
``original-point`` changes only the decision's next-node constraint; it is a
degeneracy diagnostic, not literal original training/recovery. See
docs/modeling/L2_E0_Mechanism_Verification.md.
"""

from hashlib import sha256
import json
from math import isfinite
from typing import Protocol
from collections.abc import Callable

from .contracts_safcf import (
    StorageRecourse,
    PiecewiseFutureCost,
    FutureCostCut,
    SAFCFDecisionInput,
    EnergySoftBounds,
)
from .contracts_safcf_study import (
    SAFCFRecoveryModel,
    SAFCFRecoveryTraining,
    SAFCFRecoverySettings,
    SAFCFPriceScenario,
    SAFCFRecoveryStep,
    SAFCFRecoveryResult,
    SAFCFWeightValidation,
    SAFCFWeightScore,
)
from .application_safcf import RecourseOracle, train_safcf_recourse, online_future_cuts
from .domain_safcf import (
    reachable_soft_bounds,
    original_soft_bounds,
    observed_scenario_weights,
)
from .domain_safcf_decision import safcf_scalar_decision


class PriceScenarioProvider(Protocol):
    def __call__(
        self, observed: tuple[float, ...], horizon: int, count: int, seed: int
    ) -> tuple[tuple[float, ...], ...]: ...


def _mpc_step(
    model: SAFCFRecoveryModel,
    bounds: EnergySoftBounds,
    k: int,
    energy: float,
    prices: tuple[float, ...],
    weights: tuple[float, ...],
    published: int,
    oracle: RecourseOracle,
) -> SAFCFRecoveryStep:
    baseline = dict(
        index=k,
        energy_before_mwh=energy,
        energy_after_mwh=energy,
        storage_output_mw=0,
        cost_cny=0,
        scenario_weights=weights,
        forecast_publication_step=published,
    )
    if any(
        a > b
        for a, b in zip(
            bounds.lower_mwh[k + 1 :], bounds.upper_mwh[k + 1 :], strict=True
        )
    ):
        return SAFCFRecoveryStep.model_validate(
            baseline
            | {
                "status": "infeasible",
                "reason": "literal future energy band is empty; hold",
            }
        )
    request = StorageRecourse(
        prices_cny_per_mwh=prices,
        lower_energy_mwh=(model.energy_min_mwh, *bounds.lower_mwh[k + 1 :]),
        upper_energy_mwh=(model.energy_max_mwh, *bounds.upper_mwh[k + 1 :]),
        charge_limit_mw=model.charge_limit_mw,
        discharge_limit_mw=model.discharge_limit_mw,
        eta_charge=model.eta_charge,
        eta_discharge=model.eta_discharge,
        step_hours=model.step_hours,
    )
    estimate = oracle(request, energy)
    target = estimate.first_next_energy_mwh
    if estimate.status != "optimal" or target is None:
        return SAFCFRecoveryStep.model_validate(
            baseline
            | {
                "status": "infeasible"
                if estimate.status == "infeasible"
                else "unknown",
                "reason": "MPC recourse has no valid first action; hold",
            }
        )
    low = max(
        bounds.lower_mwh[k + 1],
        energy - model.discharge_limit_mw * model.step_hours / model.eta_discharge,
    )
    high = min(
        bounds.upper_mwh[k + 1],
        energy + model.charge_limit_mw * model.step_hours * model.eta_charge,
    )
    if low > high or target < low - 1e-7 or target > high + 1e-7:
        return SAFCFRecoveryStep.model_validate(
            baseline
            | {
                "status": "unknown",
                "reason": "MPC first action violates energy/power constraints beyond 1e-7 MWh numerical tolerance; hold",
            }
        )
    adjusted = max(low, min(high, target))
    choice = safcf_scalar_decision(
        SAFCFDecisionInput(
            energy_mwh=energy,
            next_lower_mwh=adjusted,
            next_upper_mwh=adjusted,
            charge_limit_mw=model.charge_limit_mw,
            discharge_limit_mw=model.discharge_limit_mw,
            eta_charge=model.eta_charge,
            eta_discharge=model.eta_discharge,
            step_hours=model.step_hours,
            observed_price_cny_per_mwh=prices[0],
            online_cuts=(FutureCostCut(intercept_cny=0, slope_cny_per_mwh=0),),
            offline=PiecewiseFutureCost(
                knots_mwh=(model.energy_min_mwh, model.energy_max_mwh), costs_cny=(0, 0)
            ),
            offline_weight=0,
        )
    )
    return SAFCFRecoveryStep.model_validate(
        baseline
        | {
            "status": choice.status,
            "energy_after_mwh": choice.next_energy_mwh
            if choice.next_energy_mwh is not None
            else energy,
            "storage_output_mw": choice.storage_output_mw or 0,
            "cost_cny": choice.immediate_cost_cny or 0,
            "reason": "MPC first-energy round-off clipped within 1e-7 MWh"
            if adjusted != target
            else choice.reason,
        }
    )


def _repaired(model: SAFCFRecoveryModel) -> EnergySoftBounds:
    limits = (
        -model.discharge_limit_mw * model.step_hours / model.eta_discharge,
        model.charge_limit_mw * model.step_hours * model.eta_charge,
    )
    return reachable_soft_bounds(
        model.energy_min_mwh,
        model.energy_max_mwh,
        model.terminal_energy_mwh,
        (limits,) * len(model.planned_increments_mwh),
    )


def _recourse(
    model: SAFCFRecoveryModel,
    prices: tuple[float, ...],
    bounds: EnergySoftBounds,
    start: int,
) -> StorageRecourse:
    return StorageRecourse(
        prices_cny_per_mwh=prices,
        lower_energy_mwh=bounds.lower_mwh[start:],
        upper_energy_mwh=bounds.upper_mwh[start:],
        charge_limit_mw=model.charge_limit_mw,
        discharge_limit_mw=model.discharge_limit_mw,
        eta_charge=model.eta_charge,
        eta_discharge=model.eta_discharge,
        step_hours=model.step_hours,
    )


def _grid(low: float, high: float, count: int) -> tuple[float, ...]:
    if low == high:
        return (low,)
    return tuple(low + (high - low) * i / (count - 1) for i in range(count))


def train_safcf_recovery(
    model: SAFCFRecoveryModel,
    samples: tuple[SAFCFPriceScenario, ...],
    oracle: RecourseOracle,
    *,
    grid_points: int = 9,
) -> SAFCFRecoveryTraining:
    n = len(model.planned_increments_mwh)
    if (
        grid_points < 2
        or grid_points > 100
        or not samples
        or any(len(s.prices_cny_per_mwh) != n for s in samples)
    ):
        raise ValueError(
            "training trajectories/grid do not match declared recovery horizon"
        )
    seeds = tuple(s.seed for s in samples)
    if len(set(seeds)) != len(seeds) or any(not 20001 <= s <= 20600 for s in seeds):
        raise ValueError("training requires unique reserved seeds 20001–20600")
    bounds = _repaired(model)
    values: list[PiecewiseFutureCost] = []
    for step in range(n):
        if step == n - 1:
            values.append(
                PiecewiseFutureCost(
                    knots_mwh=(model.energy_min_mwh, model.energy_max_mwh),
                    costs_cny=(0, 0),
                )
            )
        else:
            estimates = tuple(
                (
                    s.seed,
                    _recourse(
                        model, s.prices_cny_per_mwh[step + 1 :], bounds, step + 1
                    ),
                )
                for s in samples
            )
            values.append(
                train_safcf_recourse(
                    estimates,
                    _grid(
                        bounds.lower_mwh[step + 1],
                        bounds.upper_mwh[step + 1],
                        grid_points,
                    ),
                    oracle,
                ).future_cost
            )
    return SAFCFRecoveryTraining(
        physical=model,
        seeds=seeds,
        sample_sha256=sha256(
            json.dumps(
                [s.model_dump(mode="json") for s in samples], sort_keys=True
            ).encode()
        ).hexdigest(),
        future_costs=tuple(values),
        grid_points=grid_points,
    )


def _weighted_cuts(
    groups: tuple[tuple[FutureCostCut, ...], ...],
    weights: tuple[float, ...],
    low: float,
    high: float,
) -> tuple[FutureCostCut, ...]:
    def value(x: float) -> float:
        return sum(
            w * max(c.intercept_cny + c.slope_cny_per_mwh * x for c in cuts)
            for w, cuts in zip(weights, groups, strict=True)
        )

    if low == high:
        return (FutureCostCut(intercept_cny=value(low), slope_cny_per_mwh=0),)
    points = {low, high}
    for cuts in groups:
        for i, a in enumerate(cuts):
            for b in cuts[i + 1 :]:
                if a.slope_cny_per_mwh != b.slope_cny_per_mwh:
                    x = (b.intercept_cny - a.intercept_cny) / (
                        a.slope_cny_per_mwh - b.slope_cny_per_mwh
                    )
                    if low < x < high:
                        points.add(x)
    ordered = tuple(sorted(points))
    combined: list[FutureCostCut] = []
    for left, right in zip(ordered[:-1], ordered[1:], strict=True):
        midpoint = (left + right) / 2
        active = tuple(
            max(cuts, key=lambda c: c.intercept_cny + c.slope_cny_per_mwh * midpoint)
            for cuts in groups
        )
        combined.append(
            FutureCostCut(
                intercept_cny=sum(
                    w * c.intercept_cny for w, c in zip(weights, active, strict=True)
                ),
                slope_cny_per_mwh=sum(
                    w * c.slope_cny_per_mwh
                    for w, c in zip(weights, active, strict=True)
                ),
            )
        )
    # Sum of maxima is the maximum over active affine combinations. Retain
    # slopes directly; divided differences at near-coincident kinks are unstable.
    return tuple(dict.fromkeys(combined))


def run_safcf_recovery(
    training: SAFCFRecoveryTraining,
    actual: SAFCFPriceScenario,
    initial_energy_mwh: float,
    history_prices: tuple[float, ...],
    settings: SAFCFRecoverySettings,
    oracle: RecourseOracle,
    forecaster: PriceScenarioProvider,
    *,
    clock: Callable[[], float] | None = None,
) -> SAFCFRecoveryResult:
    model = training.physical
    n = len(model.planned_increments_mwh)
    if (
        len(actual.prices_cny_per_mwh) != n
        or len(training.future_costs) != n
        or not model.energy_min_mwh <= initial_energy_mwh <= model.energy_max_mwh
        or not history_prices
        or any(not isfinite(p) or p < 0 for p in history_prices)
    ):
        raise ValueError("recovery inputs/history do not match frozen physical model")
    repaired = _repaired(model)
    bounds = (
        original_soft_bounds(
            model.energy_min_mwh,
            model.energy_max_mwh,
            model.terminal_energy_mwh,
            model.planned_increments_mwh,
        )
        if settings.band == "original-point"
        else repaired
    )
    steps: list[SAFCFRecoveryStep] = []
    energy = initial_energy_mwh
    published = 0
    scenarios: tuple[tuple[float, ...], ...] = ()
    cached: dict[int, tuple[tuple[FutureCostCut, ...], ...]] = {}
    fit_error = ""
    zero = (FutureCostCut(intercept_cny=0, slope_cny_per_mwh=0),)
    for k, price in enumerate(actual.prices_cny_per_mwh):
        started = clock() if clock is not None else 0.0

        def record(step: SAFCFRecoveryStep) -> None:
            steps.append(
                step.model_copy(
                    update={
                        "elapsed_seconds": clock() - started
                        if clock is not None
                        else None
                    }
                )
            )

        if k % settings.online_update_steps == 0:
            published = k
            # Only prices already observed are passed to the forecast port.
            future = (
                forecaster(
                    (*history_prices, *actual.prices_cny_per_mwh[: k + 1]),
                    n - k - 1,
                    settings.scenario_count,
                    actual.seed * 100000 + k,
                )
                if settings.policy in ("safcf", "online-only", "mpc")
                else ((price,) * (n - k - 1),) * settings.scenario_count
            )
            if len(future) != settings.scenario_count or any(
                len(row) != n - k - 1 or any(not isfinite(p) or p < 0 for p in row)
                for row in future
            ):
                raise ValueError("forecaster returned invalid price scenario axes")
            scenarios = tuple((price, *row) for row in future)
            cached = {}
            fit_error = ""
            try:
                for j in range(k, min(n, k + settings.online_update_steps)):
                    cached[j] = tuple(
                        zero
                        if j == n - 1 or settings.policy not in ("safcf", "online-only")
                        else online_future_cuts(
                            _recourse(model, s[j - k + 1 :], repaired, j + 1),
                            _grid(
                                repaired.lower_mwh[j + 1],
                                repaired.upper_mwh[j + 1],
                                settings.online_grid_points,
                            ),
                            oracle,
                        )
                        for s in scenarios
                    )
            except ValueError as exc:
                fit_error = str(exc)
        weights = observed_scenario_weights(
            actual.prices_cny_per_mwh[published : k + 1],
            tuple(s[: k - published + 1] for s in scenarios),
            settings.temperature_cny_per_mwh,
        )
        if settings.policy == "mpc":
            expected = (
                price,
                *(
                    sum(
                        w * s[j - published]
                        for w, s in zip(weights, scenarios, strict=True)
                    )
                    for j in range(k + 1, n)
                ),
            )
            step = _mpc_step(
                model, bounds, k, energy, expected, weights, published, oracle
            )
            record(step)
            energy = step.energy_after_mwh
            continue
        offline = training.future_costs[k]
        on = (
            zero
            if fit_error
            else _weighted_cuts(
                cached[k], weights, repaired.lower_mwh[k + 1], repaired.upper_mwh[k + 1]
            )
        )
        weight = (
            settings.offline_weight
            if settings.policy == "safcf"
            else 1.0
            if settings.policy == "offline-only"
            else 0.0
        )
        if settings.policy == "myopic":
            on = zero
        if fit_error and settings.policy in ("safcf", "online-only"):
            record(
                SAFCFRecoveryStep(
                    index=k,
                    energy_before_mwh=energy,
                    energy_after_mwh=energy,
                    storage_output_mw=0,
                    status="unknown",
                    cost_cny=0,
                    scenario_weights=weights,
                    forecast_publication_step=published,
                    reason="online fit unknown; hold: " + fit_error,
                )
            )
            continue
        choice = safcf_scalar_decision(
            SAFCFDecisionInput(
                energy_mwh=energy,
                next_lower_mwh=bounds.lower_mwh[k + 1],
                next_upper_mwh=bounds.upper_mwh[k + 1],
                charge_limit_mw=model.charge_limit_mw,
                discharge_limit_mw=model.discharge_limit_mw,
                eta_charge=model.eta_charge,
                eta_discharge=model.eta_discharge,
                step_hours=model.step_hours,
                observed_price_cny_per_mwh=price,
                online_cuts=on,
                offline=offline,
                offline_weight=weight,
            )
        )
        before = energy
        energy = (
            choice.next_energy_mwh if choice.next_energy_mwh is not None else energy
        )
        record(
            SAFCFRecoveryStep(
                index=k,
                energy_before_mwh=before,
                energy_after_mwh=energy,
                storage_output_mw=choice.storage_output_mw or 0,
                status=choice.status,
                cost_cny=choice.immediate_cost_cny or 0,
                scenario_weights=weights,
                forecast_publication_step=published,
                reason=choice.reason,
            )
        )
    error = abs(energy - model.terminal_energy_mwh)
    return SAFCFRecoveryResult(
        settings=settings,
        seed=actual.seed,
        training_sha256=sha256(training.model_dump_json().encode()).hexdigest(),
        input_sha256=sha256(
            json.dumps(
                {
                    "actual": actual.model_dump(mode="json"),
                    "initial": initial_energy_mwh,
                    "history": history_prices,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest(),
        bounds=bounds,
        steps=tuple(steps),
        complete=all(s.status == "optimal" for s in steps) and error <= 1e-8,
        terminal_error_mwh=error,
        total_cost_cny=sum(s.cost_cny for s in steps),
    )


def validate_safcf_weight(
    training: SAFCFRecoveryTraining,
    samples: tuple[SAFCFPriceScenario, ...],
    initial_energy_mwh: float,
    history_prices: tuple[float, ...],
    settings: SAFCFRecoverySettings,
    weights: tuple[float, ...],
    oracle: RecourseOracle,
    forecaster: PriceScenarioProvider,
    *,
    forecast_sha256: str = "",
) -> SAFCFWeightValidation:
    seeds = tuple(s.seed for s in samples)
    if (
        not seeds
        or len(set(seeds)) != len(seeds)
        or any(not 1001 <= s <= 1100 for s in seeds)
    ):
        raise ValueError(
            "weight selection requires unique validation seeds 1001–1100; no test seeds"
        )
    if (
        not weights
        or tuple(sorted(set(weights))) != weights
        or any(not 0 <= w <= 1 for w in weights)
    ):
        raise ValueError("declare a unique sorted weight grid in [0,1]")
    scores: list[SAFCFWeightScore] = []
    for w in weights:
        configured = settings.model_copy(
            update={"policy": "safcf", "offline_weight": w}
        )
        results = tuple(
            run_safcf_recovery(
                training,
                s,
                initial_energy_mwh,
                history_prices,
                configured,
                oracle,
                forecaster,
            )
            for s in samples
        )
        scores.append(
            SAFCFWeightScore(
                weight=w,
                failed_runs=sum(not r.complete for r in results),
                total_recorded_cost_cny=sum(r.total_cost_cny for r in results),
                result_sha256=tuple(
                    sha256(r.model_dump_json().encode()).hexdigest() for r in results
                ),
            )
        )
    best = min(
        scores, key=lambda s: (s.failed_runs, s.total_recorded_cost_cny, s.weight)
    )
    return SAFCFWeightValidation(
        seeds=seeds,
        training_sha256=sha256(training.model_dump_json().encode()).hexdigest(),
        scores=tuple(scores),
        selected_weight=best.weight,
        settings=settings.model_copy(update={"policy": "safcf"}),
        forecast_sha256=forecast_sha256,
    )
