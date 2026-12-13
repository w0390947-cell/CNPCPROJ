"""Screen loss-directed recovery against a common nominal operating point."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache

from oilfield_energy.modules.dispatch.contracts import RegionalLossVoltageOption
from oilfield_energy.modules.power_flow.contracts import (
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
)
from oilfield_energy.modules.resources.api import sample_device_power
from oilfield_energy.modules.resources.contracts import DeviceState, TubeCommand

from .contracts_safety import (
    ClusterContinuation,
    ClusterForecast,
    ClusterRegionDomain,
    ClusterSafetyDomain,
)
from .network_objectives import (
    ClusterObjectiveMetrics,
    NetworkObjectivePoint,
    combine_objectives,
    observe_objectives,
    summarize_objectives,
)
from .safety_network import forecast_at, model_at

_SAMPLE_SECONDS = 15
_FRACTIONS = (1.0, 0.5, 0.25, 0.125)
_LOCAL_SVG_FRACTIONS = (0.5, 0.25, 0.125, 0.0625)
_JOINT_ATTEMPTS = 8

LossVoltageSelector = Callable[
    [tuple[tuple[RegionalLossVoltageOption, ...], ...], float, tuple[tuple[int, ...], ...], tuple[tuple[int, int], ...]],
    tuple[int, ...] | None,
]
_MeasuredCommand = tuple[TubeCommand, ClusterObjectiveMetrics]
_OpeningLossScorer = Callable[[tuple[TubeCommand, ...]], ClusterObjectiveMetrics]


@dataclass(frozen=True)
class _LossCandidate:
    region: int
    command: TubeCommand
    metrics: ClusterObjectiveMetrics
    loss_reduction_mwh: float


def _opening_loss_scorer(
    region: ClusterRegionDomain,
    opening: DeviceState,
    minute: int,
    observed: ClusterForecast,
    recovery_minutes: int,
) -> _OpeningLossScorer:
    """Reuse identical AC scoring points within one region and recovery window."""
    demands = (observed, *(forecast_at(region, minute + offset) for offset in range(1, recovery_minutes)))
    models = tuple(model_at(region, minute + offset) for offset in range(recovery_minutes))
    loads = tuple((
        tuple((p.low + p.high) / 2 for p in demand.load_p_mw),
        tuple((q.low + q.high) / 2 for q in demand.load_q_mvar),
    ) for demand in demands)

    @lru_cache(maxsize=512)
    def observe(offset: int, p_mw: tuple[float, ...], q_mvar: tuple[float, ...]) -> NetworkObjectivePoint:
        load_p, load_q = loads[offset]
        return observe_objectives(region.network, models[offset], load_p, load_q, p_mw, q_mvar)

    @lru_cache(maxsize=128)
    def score(commands: tuple[TubeCommand, ...]) -> ClusterObjectiveMetrics:
        state = opening
        samples: list[tuple[NetworkObjectivePoint, float, float, float]] = []
        for offset, (model, action) in enumerate(zip(models, commands, strict=True)):
            state, powers = sample_device_power(model, state, action, step_seconds=_SAMPLE_SECONDS)
            samples.extend(
                (observe(offset, p_mw, q_mvar), _SAMPLE_SECONDS / 3600, 0.0, 0.0)
                for p_mw, q_mvar in powers
            )
        return summarize_objectives(samples)

    return score


def prefer_loss_schedule(
    domain: ClusterSafetyDomain, retained: ClusterContinuation, alternate: ClusterContinuation,
    budget_pu2: float | None,
) -> ClusterContinuation:
    """Choose between two certified full schedules under the same published loads."""
    size = len(domain.regions[0].forecasts)
    for plan in (retained, alternate):
        if (
            plan.context_id != domain.context_id or plan.start_minute != 0
            or plan.initial != retained.initial or plan.valid_until_minute != size
            or len(plan.commands) != size
        ):
            raise ValueError("startup alternatives must cover the same domain and horizon")
    original: list[ClusterObjectiveMetrics] = []
    revised: list[ClusterObjectiveMetrics] = []
    for region, old, new in zip(
        domain.regions, zip(*retained.commands, strict=True), zip(*alternate.commands, strict=True), strict=True,
    ):
        score = _opening_loss_scorer(region, region.initial, 0, region.forecasts[0], size)
        original.append(score(old))
        revised.append(score(new))
    base, trial = combine_objectives(original), combine_objectives(revised)
    assert base is not None and trial is not None
    if (
        trial.active_loss_mwh < base.active_loss_mwh
        and trial.mean_voltage_deviation_pu2 <= base.mean_voltage_deviation_pu2
        and (budget_pu2 is None or trial.mean_voltage_deviation_pu2 <= budget_pu2)
    ):
        return alternate
    return retained


def _loss_adjustments(
    region: ClusterRegionDomain, retained: TubeCommand, proposal: TubeCommand,
) -> Iterator[TubeCommand]:
    for axis, existing, target in (
        ("q_mvar", retained.q_mvar, proposal.q_mvar),
        ("p_mw", retained.p_mw, proposal.p_mw),
    ):
        delta = tuple(
            new - old if axis == "q_mvar" or device.kind in ("wind", "pv") else 0.0
            for old, new, device in zip(existing, target, region.devices.resources, strict=True)
        )
        if not any(delta):
            continue
        for fraction in _FRACTIONS:
            yield retained.model_copy(update={axis: tuple(
                value + fraction * change for value, change in zip(existing, delta, strict=True)
            )})


def _retained_recovery_commands(
    domain: ClusterSafetyDomain, retained_plan: ClusterContinuation, minute: int,
) -> tuple[tuple[TubeCommand, ...], ...]:
    offset = minute - retained_plan.start_minute
    return retained_plan.commands[offset : offset + domain.policy.loss_recovery_minutes]


def retained_voltage_budget(
    domain: ClusterSafetyDomain,
    state: tuple[DeviceState, ...],
    observed: tuple[ClusterForecast, ...],
    minute: int,
    retained_plan: ClusterContinuation,
) -> float:
    """Score the retained command path from the measured window opening.

    The result is a nominal planning ceiling on mean absolute deviations of
    squared bus voltage. All physical voltage limits still apply independently.
    """
    if (
        retained_plan.context_id != domain.context_id
        or minute < 0
        or retained_plan.valid_until_minute is None
        or not retained_plan.start_minute <= minute < retained_plan.valid_until_minute
    ):
        raise ValueError("no retained schedule for this opening")
    commands = _retained_recovery_commands(domain, retained_plan, minute)
    if not commands:
        raise ValueError("empty retained voltage comparison")
    scores = [
        _opening_loss_scorer(region, initial, minute, load, len(commands))(path)
        for region, initial, load, path in zip(
            domain.regions, state, observed, zip(*commands, strict=True), strict=True
        )
    ]
    metrics = combine_objectives(scores)
    if metrics is None or metrics.mean_voltage_deviation_pu2 <= 0:
        raise ValueError("no positive voltage deviation budget")
    return metrics.mean_voltage_deviation_pu2


def _local_svg_adjustments(region: ClusterRegionDomain, retained: TubeCommand) -> Iterator[TubeCommand]:
    """Offer reactive-only recovery when no economic dispatch was admitted."""
    movement = region.devices.aggregate_q_ramp_mvar / region.devices.alpha_q
    for index, resource in enumerate(region.devices.resources):
        if resource.kind != "svg":
            continue
        present = retained.q_mvar[index]
        for target in (resource.q.low, resource.q.high):
            delta = min(movement, max(-movement, target - present))
            if delta:
                for fraction in _LOCAL_SVG_FRACTIONS:
                    q = (*retained.q_mvar[:index], present + fraction * delta, *retained.q_mvar[index + 1:])
                    yield retained.model_copy(update={"q_mvar": q})


def preserve_active_schedule(
    domain: ClusterSafetyDomain, retained: tuple[TubeCommand, ...], proposal: tuple[TubeCommand, ...],
) -> tuple[TubeCommand, ...]:
    """Keep storage P and never ask for less renewable generation than the retained plan."""
    adjusted: list[TubeCommand] = []
    for region, base, trial in zip(domain.regions, retained, proposal, strict=True):
        power = tuple(
            max(old, new) if device.kind in ("wind", "pv") else old
            for device, old, new in zip(region.devices.resources, base.p_mw, trial.p_mw, strict=True)
        )
        adjusted.append(trial if power == trial.p_mw else trial.model_copy(update={"p_mw": power}))
    return tuple(adjusted)


def require_loss_improvement(
    domain: ClusterSafetyDomain,
    state: tuple[DeviceState, ...],
    observed: tuple[ClusterForecast, ...],
    minute: int,
    retained_plan: ClusterContinuation,
    proposal: tuple[TubeCommand, ...],
    *,
    voltage_budget_pu2: float | None,
) -> None:
    """Apply the recovery objective to a complete jointly certified proposal."""
    retained = _retained_recovery_commands(domain, retained_plan, minute)
    baseline_scores: list[ClusterObjectiveMetrics] = []
    proposal_scores: list[ClusterObjectiveMetrics] = []
    try:
        for region, opening, demand, base, command in zip(
            domain.regions, state, observed, zip(*retained, strict=True), proposal, strict=True,
        ):
            score = _opening_loss_scorer(region, opening, minute, demand, len(base))
            nominal = score(base)
            baseline_scores.append(nominal)
            proposal_scores.append(score((command, *base[1:])))
    except (ValueError, RuntimeError, FloatingPointError, OverflowError) as error:
        raise ValueError(f"无法比较候选与备用恢复期的预计网损：{error}") from error
    baseline = combine_objectives(baseline_scores)
    candidate = combine_objectives(proposal_scores)
    assert baseline is not None and candidate is not None
    if voltage_budget_pu2 is not None and candidate.mean_voltage_deviation_pu2 > voltage_budget_pu2:
        raise ValueError(
            f"候选恢复期预计平均电压偏差 {candidate.mean_voltage_deviation_pu2:.9g} pu²"
            f"超过规划预算 {voltage_budget_pu2:.9g} pu²。"
        )
    if candidate.active_loss_mwh >= baseline.active_loss_mwh:
        raise ValueError(
            f"候选恢复期预计网损 {candidate.active_loss_mwh:.9g} MWh"
            f"未低于备用的 {baseline.active_loss_mwh:.9g} MWh。"
        )


def _certify_budgeted_options(
    regions: tuple[ClusterRegionDomain, ...],
    options: list[list[_MeasuredCommand]],
    voltage_budget_pu2: float,
    select: LossVoltageSelector,
    certify: Callable[[tuple[TubeCommand, ...]], ClusterContinuation],
    *,
    maximum_attempts: int = _JOINT_ATTEMPTS,
) -> ClusterContinuation | None:
    nominal = combine_objectives([choices[0][1] for choices in options])
    assert nominal is not None
    scores = tuple(tuple(RegionalLossVoltageOption(
        value.active_loss_mwh, value.mean_voltage_deviation_pu2 * value.bus_hours,
    ) for _, value in choices) for choices in options)
    excluded_combinations: list[tuple[int, ...]] = []
    excluded_regions: list[tuple[int, int]] = []
    axes = {region.region: i for i, region in enumerate(regions)}
    for _ in range(maximum_attempts):
        selection = select(
            scores, voltage_budget_pu2 * nominal.bus_hours,
            tuple(excluded_combinations), tuple(excluded_regions),
        )
        if selection is None:
            return None
        if len(selection) != len(options) or any(
            not 0 <= chosen < len(choices) for chosen, choices in zip(selection, options, strict=True)
        ):
            raise ValueError("loss recovery selector returned invalid regional options")
        chosen = [choices[i] for choices, i in zip(options, selection, strict=True)]
        metrics = combine_objectives([score for _, score in chosen])
        assert metrics is not None
        if metrics.active_loss_mwh >= nominal.active_loss_mwh:
            return None
        if metrics.mean_voltage_deviation_pu2 > voltage_budget_pu2:
            excluded_combinations.append(selection)
            continue
        try:
            return certify(tuple(command for command, _ in chosen))
        except (NetworkEnvelopeFailure, PowerFactorEnvelopeFailure) as error:
            region = axes.get(error.region) if error.region is not None else None
            if region is not None and selection[region] != 0:
                # Skip this regional trial in this recovery window. The joint
                # certificate still adjudicates each replacement combination.
                excluded_regions.append((region, selection[region]))
            else:
                excluded_combinations.append(selection)
        except ValueError:
            excluded_combinations.append(selection)
    return None


def recover_observed_loss_channels(
    domain: ClusterSafetyDomain,
    state: tuple[DeviceState, ...],
    observed: tuple[ClusterForecast, ...],
    minute: int,
    retained_plan: ClusterContinuation,
    proposal: tuple[TubeCommand, ...] | None,
    certify: Callable[[tuple[TubeCommand, ...]], ClusterContinuation],
    *,
    voltage_budget_pu2: float | None,
    select_loss_options: LossVoltageSelector | None = None,
) -> ClusterContinuation | None:
    """Compare a regional edit and the retained plan over the same recovery horizon."""
    if proposal is None and not any(
        device.kind == "svg" for region in domain.regions for device in region.devices.resources
    ):
        return None
    # The score follows the same retained commands that certify_candidate rejoins.
    retained = _retained_recovery_commands(domain, retained_plan, minute)
    if not retained:
        raise ValueError("loss recovery requires a retained command at the opening minute")
    scorers = tuple(
        _opening_loss_scorer(region, opening, minute, demand, len(retained))
        for region, opening, demand in zip(domain.regions, state, observed, strict=True)
    )
    return _recover_opening_options(
        domain.regions, retained, scorers, proposal, certify,
        voltage_budget_pu2=voltage_budget_pu2, select_loss_options=select_loss_options,
    )


def _recover_opening_options(
    regions: tuple[ClusterRegionDomain, ...],
    retained_window: tuple[tuple[TubeCommand, ...], ...],
    scorers: tuple[_OpeningLossScorer, ...],
    proposal: tuple[TubeCommand, ...] | None,
    certify: Callable[[tuple[TubeCommand, ...]], ClusterContinuation],
    *,
    voltage_budget_pu2: float | None,
    select_loss_options: LossVoltageSelector | None,
) -> ClusterContinuation | None:
    retained = retained_window[0]
    options: list[list[_MeasuredCommand]] = []
    candidates: list[_LossCandidate] = []
    goals = proposal if proposal is not None else (None,) * len(retained)
    for i, (region, score, baseline, goal) in enumerate(zip(
        regions, scorers, zip(*retained_window, strict=True), goals, strict=True,
    )):
        base, *recovery = baseline
        nominal = score(baseline)
        choices = [(base, nominal)]
        adjustments = _local_svg_adjustments(region, base) if goal is None else _loss_adjustments(region, base, goal)
        for command in dict.fromkeys(adjustments):
            if command == base:
                continue
            try:
                metrics = score((command, *recovery))
            except (ValueError, RuntimeError, FloatingPointError, OverflowError):
                continue
            choices.append((command, metrics))
            decrease = nominal.active_loss_mwh - metrics.active_loss_mwh
            if decrease > 0:
                candidates.append(_LossCandidate(i, command, metrics, decrease))
        options.append(choices)

    if voltage_budget_pu2 is not None and select_loss_options is not None:
        def certify_local_trial(commands: tuple[TubeCommand, ...]) -> ClusterContinuation:
            try:
                return certify(commands)
            except ValueError:
                # Refine the selected devices before trying larger adjustments
                # elsewhere under the same binding network limit.
                refined = _recover_opening_options(
                    regions, retained_window, scorers, commands, certify,
                    voltage_budget_pu2=voltage_budget_pu2,
                    select_loss_options=select_loss_options,
                )
                if refined is None:
                    raise
                return refined

        proof = _certify_budgeted_options(
            regions, options, voltage_budget_pu2, select_loss_options,
            certify_local_trial if proposal is None else certify,
            maximum_attempts=1 if proposal is None else _JOINT_ATTEMPTS,
        )
        if proof is not None:
            return proof

    selected = list(retained)
    selected_metrics = [choices[0][1] for choices in options]
    proof: ClusterContinuation | None = None
    for candidate in sorted(candidates, key=lambda row: -row.loss_reduction_mwh):
        i = candidate.region
        if selected[i] != retained[i]:
            continue
        if voltage_budget_pu2 is not None:
            metrics = combine_objectives([*selected_metrics[:i], candidate.metrics, *selected_metrics[i + 1 :]])
            assert metrics is not None
            if metrics.mean_voltage_deviation_pu2 > voltage_budget_pu2:
                continue
        trial = (*selected[:i], candidate.command, *selected[i + 1 :])
        try:
            accepted = certify(trial)
        except ValueError:
            continue
        proof, selected[i], selected_metrics[i] = accepted, candidate.command, candidate.metrics
    return proof
