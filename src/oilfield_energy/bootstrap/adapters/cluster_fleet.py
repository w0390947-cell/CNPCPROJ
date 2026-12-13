"""Joint cluster planning and synchronized execution of the shared device model."""

from collections.abc import Callable
from dataclasses import replace
from math import acos, isfinite, tan
from typing import Protocol

from oilfield_energy.kernel.observability import ExecutionObserver
from oilfield_energy.modules.dispatch.api import forecast_pcc_reserve, solve_for_quality
from oilfield_energy.modules.dispatch.contracts import (
    AssessedIntervalPlanFailure,
    ClusterIntervalDispatchInput,
    ClusterIntervalDispatchSolution,
    ClusterIntervalObjective,
    ComputationQualityPolicy,
    IntervalDispatchInput,
    IntervalLoadMargin,
    IntervalNetworkReserve,
    IntervalNoSolution,
    LoadDeviation,
    OptimizationAttempt,
    PQPlanningInput,
    ReactivePlanningPolicy,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.dispatch.highs import select_loss_voltage_options
from oilfield_energy.modules.dispatch.scip import (
    SCIP_FEASIBILITY_TOLERANCE,
    IntervalTrace,
    solve_cluster_intervals,
)
from oilfield_energy.modules.power_flow.contracts import (
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
    PowerInterval,
)
from oilfield_energy.modules.resources.contracts import DeviceState
from oilfield_energy.modules.studies.contracts import ExternalCycle
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    FleetClusterFeedback,
    FleetClusterWindow,
    ForecastReview,
    NetworkObjectivePoint,
    ReserveKey,
    certify_cluster_forecast_hull,
    certify_cluster_joint_boxes,
    forecast_ac_check,
    load_deviation,
    observe_objectives,
    require_parent_import_capacity,
    run_device_feedback,
    scheduled_box,
    summarize_objectives,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterObjectiveMetrics,
    ClusterSafetyDomain,
    ClusterSafetyStep,
    ExecutionCheck,
    RegionalExecution,
)

from .cluster_opening_reserve import opening_reserve
from .interval_pf_recovery import (
    PFHeadroom,
    candidate_ac_span,
    certified_interval_plan,
    interval_headroom,
    record_pf_recovery,
)
from .single_interval import IntervalNumericalPorts, checkpoint_transition, first_interval_commands
from .single_planning import prepare_joint_pq


class ClusterIntervalSolver(Protocol):
    def __call__(
        self,
        inputs: ClusterIntervalDispatchInput,
        *,
        trace: IntervalTrace,
        joint_pq: dict[str, PQPlanningInput],
        feasibility_start: bool,
    ) -> ClusterIntervalDispatchSolution: ...


def nominal_cluster_objectives(
    domain: ClusterSafetyDomain,
    joint_request: ClusterIntervalDispatchInput,
    plans: tuple[RegionalExecution, ...],
) -> ClusterObjectiveMetrics:
    samples: list[tuple[NetworkObjectivePoint, float, float, float]] = []
    for region, (_, request), plan in zip(
        domain.regions, joint_request.regions, plans, strict=True
    ):
        ids = tuple(device.resource_id for device in region.devices.resources)
        for period, (p, q, tariff) in enumerate(
            zip(
                request.p_load_mw,
                request.q_load_mvar,
                request.purchase_price,
                strict=True,
            )
        ):
            point = observe_objectives(
                region.network,
                region.devices,
                p,
                q,
                tuple(plan.resource_p_mw[id_][period] for id_ in ids),
                tuple(plan.resource_q_mvar[id_][period] for id_ in ids),
            )
            samples.append(
                (
                    point,
                    request.clock.duration(period) / 60,
                    tariff,
                    request.storage_throughput_price,
                )
            )
    return summarize_objectives(samples)


def coordinate_fleet_window(
    domain: ClusterSafetyDomain,
    ports: tuple[IntervalNumericalPorts, ...],
    states: tuple[DeviceState, ...],
    minute: int,
    solver_seconds: float,
    *,
    stop_period: int | None = None,
    terminal_targets: tuple[dict[str, float], ...] | None = None,
    trace: ExecutionObserver | None = None,
    objective: ClusterIntervalObjective | None = None,
    solver: ClusterIntervalSolver | None = None,
) -> tuple[RegionalExecution, ...]:
    """Produce independently checked regional plans on the same joint PCC axis."""
    if len(ports) != len(domain.regions) or any(
        port.region != region.region
        or port.domain.network != region.network
        or port.domain.devices != region.devices
        or len(port.domain.forecasts) != len(region.forecasts)
        or port.inputs.step_minutes != ports[0].inputs.step_minutes
        for port, region in zip(ports, domain.regions, strict=True)
    ):
        raise ValueError("cluster planning regions or physical models differ from execution")
    inputs: list[tuple[str, IntervalDispatchInput]] = []
    deviations: list[list[tuple[LoadDeviation, ...]]] = []
    reserves: dict[ReserveKey, IntervalNetworkReserve] = {}
    for index, (port, state, region) in enumerate(zip(ports, states, domain.regions, strict=True)):
        request = port.window(
            minute,
            state,
            stop_period=stop_period,
            terminal_mwh=terminal_targets[index] if terminal_targets is not None else None,
        )
        if region.receiving_scope:
            require_parent_import_capacity(
                region, minute, minute + len(request.purchase_price) * request.step_minutes,
            )
            zones = region.network.buses
            required = {
                (zones[region.network.branches[i].parent], zones[region.network.branches[i].child])
                for i in region.required_receiving_branches
            }
            parents = {
                (zones[region.network.branches[i].parent], zones[region.network.branches[i].child])
                for i in region.required_parent_receiving_branches
            }
            if not (required | parents) <= {(branch.parent, branch.child) for branch in request.branches}:
                raise ValueError(f"required receiving lines differ from the planning topology for {region.region}")
            request = replace(request, branches=tuple(
                replace(branch, minimum_receiving_mw=0.0)
                if (branch.parent, branch.child) in required and branch.minimum_receiving_mw is None
                else replace(branch, minimum_parent_import_mw=0.0)
                if (branch.parent, branch.child) in parents and branch.minimum_parent_import_mw is None
                else branch
                for branch in request.branches
            ))
        if terminal_targets is not None:
            # Intermediate anchors come from the accepted reference trajectory.
            # The user's tolerance applies at the actual study deadline.
            request = replace(request, terminal_energy_tolerance_mwh=0.0)
        regional: list[tuple[LoadDeviation, ...]] = []
        loads = zip(request.p_load_mw, request.q_load_mvar, strict=True)
        for period, (load_p, load_q) in enumerate(loads):
            start = minute + period * request.step_minutes
            nominal_p, nominal_q = sum(load_p), sum(load_q)
            changes = tuple(
                load_deviation(nominal_p, nominal_q, f.load_p_mw, f.load_q_mvar)
                for f in region.forecasts[start : start + request.step_minutes]
            )
            regional.append(changes)
            reserves[port.region, period] = forecast_pcc_reserve(
                (changes,), request.min_power_factor
            )
            if objective is not None and objective.mode == "loss" and len(request.purchase_price) == 1:
                reserves[port.region, period] = opening_reserve(
                    region, state, start, request.step_minutes, load_p, load_q, reserves[port.region, period],
                )
        deviations.append(regional)
        # Retain the joint model's protection against fictitious relaxed losses.
        inputs.append(
            (port.region, replace(request, load_margin=(IntervalLoadMargin(0, 0),) * len(regional)))
        )
    step = ports[0].inputs.step_minutes
    periods = len(inputs[0][1].purchase_price)
    for t in range(periods):
        reserves[None, t] = forecast_pcc_reserve(
            tuple(region[t] for region in deviations), domain.pf_target
        )
    bases: dict[str | None, float] = {name: request.base_mva for name, request in inputs}
    bases[None] = sum(bases.values())
    scope = IntervalTrace(trace, minute=minute)

    def solve_and_check(margins: PFHeadroom, seconds: float) -> tuple[RegionalExecution, ...]:
        regions = tuple(
            (
                name,
                replace(
                    request,
                    pf_headroom_mvar=interval_headroom(margins, name, minute, step, periods),
                    network_reserve=tuple(reserves[name, t] for t in range(periods)),
                ),
            )
            for name, request in inputs
        )
        joint = ClusterIntervalDispatchInput(
            regions=regions,
            pcc_max_mw=domain.import_limit_mw,
            min_power_factor=domain.pf_target,
            solver_seconds=seconds,
            pf_headroom_mvar=interval_headroom(margins, None, minute, step, periods),
            network_reserve=tuple(reserves[None, t] for t in range(periods)),
            objective=objective or ClusterIntervalObjective(),
        )
        transitions = {
            name: prepare_joint_pq(
                port.domain,
                state,
                step=minute,
                periods=periods,
                interval=step,
                polygon_sides=16,
                policy=checkpoint_transition(request, ReactivePlanningPolicy()),
            )
            for port, state, (name, request) in zip(ports, states, regions, strict=True)
            if request.storage_checkpoints
        }
        solve = solve_cluster_intervals if solver is None else solver
        solution = solve(
            joint,
            trace=scope,
            joint_pq=transitions,
            feasibility_start=minute == 0,
        )
        review = ForecastReview(reserves, SCIP_FEASIBILITY_TOLERANCE)
        with candidate_ac_span(scope) as begin_ac:
            plans = _checked_cluster_plan(
                domain, ports, states, minute, joint, solution, review, begin_ac
            )
            if objective is None:
                return plans
            metrics = nominal_cluster_objectives(domain, joint, plans)
            budget = objective.voltage_budget_pu2
            if (
                budget is not None
                and metrics.mean_voltage_deviation_pu2 > budget + SCIP_FEASIBILITY_TOLERANCE
            ):
                raise UncertifiedIntervalPlan(
                    f"独立交流复算的平均电压平方偏差 {metrics.mean_voltage_deviation_pu2:.8f} pu²"
                    f" 超过本窗口目标预算 {budget:.8f} pu²。"
                )
            if objective.mode == "cost":
                return tuple(
                    plan.model_copy(update={"joint_network_objectives": metrics}) for plan in plans
                )
            checks = (
                ()
                if budget is None
                else (
                    ExecutionCheck(
                        code="CLUSTER_VOLTAGE_OBJECTIVE_BUDGET",
                        label="联合计划电压偏差预算的独立交流复算",
                        status="passed",
                        actual=metrics.mean_voltage_deviation_pu2,
                        limit=budget,
                        unit="pu²",
                        reason="按各计划时段的标称工况计算，统计六区非并网参考母线。",
                    ),
                )
            )
            return tuple(
                plan.model_copy(
                    update={
                        "joint_network_objectives": metrics,
                        "checks": (*plan.checks, *checks),
                        "solver_objective_cny": None,
                        "solver_lower_bound_cny": None,
                        "solver_relative_gap": solution.relative_gap
                        if isfinite(solution.relative_gap)
                        else None,
                    }
                )
                for plan in plans
            )

    plans, checks = certified_interval_plan(
        solve_and_check,
        bases,
        solver_seconds,
        reserves=reserves,
        trace=scope,
        source="reference" if minute == 0 else "rolling",
    )
    return tuple(record_pf_recovery(plan, checks) for plan in plans)


def _checked_cluster_plan(
    domain: ClusterSafetyDomain,
    ports: tuple[IntervalNumericalPorts, ...],
    states: tuple[DeviceState, ...],
    minute: int,
    joint_request: ClusterIntervalDispatchInput,
    solution: ClusterIntervalDispatchSolution,
    review: ForecastReview,
    begin_ac: Callable[[], None],
) -> tuple[RegionalExecution, ...]:
    proposals = tuple(
        port.realize(minute, state, request, solution.regions[name], review, begin_ac=begin_ac)
        for port, state, (name, request) in zip(ports, states, joint_request.regions, strict=True)
    )
    review.finish()
    plans = tuple(
        proposal.result.model_copy(
            update={
                "nominal_commands": first_interval_commands(proposal.pq_witness),
            }
        )
        for proposal in proposals
        if proposal is not None
    )
    # Check the dispatched points with the joint network authority. Its PCC
    # bounds come from AC, while the solver's branch-flow references can differ.
    regional_bounds: dict[str, list[tuple[PowerInterval, PowerInterval]]] = {
        r.region: [] for r in domain.regions
    }
    joint_bounds: list[tuple[PowerInterval, PowerInterval]] = []
    includes_load_hull = False
    for interval, at in enumerate(plans[0].time_minutes):
        when = int(at)
        if any(plan.time_minutes[interval] != at for plan in plans):
            raise ValueError("regional plans did not share the cluster clock")
        boxes = tuple(
            scheduled_box(region.devices, plan, interval)
            for region, plan in zip(domain.regions, plans, strict=True)
        )
        stop = when + ports[0].inputs.step_minutes
        shared = None
        # For longer intervals one sufficient certificate can replace many AC solves.
        # A widened load box may lose spatial and time correlations, so replay
        # the original minute boxes when it cannot prove all electrical limits.
        if stop - when > 2:
            try:
                shared = certify_cluster_forecast_hull(domain, boxes, when, stop)
            except (NetworkEnvelopeFailure, PowerFactorEnvelopeFailure):
                pass
            else:
                includes_load_hull = True
        for actual_minute in range(when, stop):
            try:
                certificates, p, q = shared or certify_cluster_joint_boxes(domain, boxes, actual_minute)
                joint_bounds.append((p, q))
                for r, cert in zip(domain.regions, certificates, strict=True):
                    assert cert.pcc_p_mw is not None and cert.pcc_q_mvar is not None
                    regional_bounds[r.region].append((cert.pcc_p_mw, cert.pcc_q_mvar))
            except (NetworkEnvelopeFailure, PowerFactorEnvelopeFailure) as failure:
                members = [
                    r
                    for r in domain.regions
                    if failure.region is None or r.region == failure.region
                ]
                network = members[0].network if failure.region is not None else None
                forecast = members[0].forecasts[actual_minute]
                base = sum(r.network.base_mva for r in members)
                if isinstance(failure, PowerFactorEnvelopeFailure) and actual_minute == when:
                    slope = tan(acos(failure.minimum))
                    if (
                        0
                        < failure.q_abs - slope * failure.p_low
                        <= 2 * SCIP_FEASIBILITY_TOLERANCE * max(1, base) * (1 + slope)
                    ):
                        raise
                review.reject(
                    interval,
                    failure,
                    network,
                    base=base,
                    maximum_p=network.pcc_max_mw if network else domain.import_limit_mw,
                    minimum_pf=network.pf_min if network else domain.pf_target,
                    model_p=sum(solution.regions[r.region].pcc_p_mw[interval] for r in members),
                    model_q=sum(solution.regions[r.region].pcc_q_mvar[interval] for r in members),
                    loads=(forecast.load_p_mw, forecast.load_q_mvar) if network else None,
                )
    review.finish()
    joint_check = forecast_ac_check(
        minute, joint_bounds, domain.pf_target, includes_load_hull=includes_load_hull,
    ).model_copy(
        update={
            "code": "JOINT_FORECAST_AC",
            "label": "集群并网点逐分钟预测校核",
        }
    )
    return tuple(
        record_pf_recovery(
            plan,
            (
                forecast_ac_check(
                    minute, regional_bounds[r.region], r.network.pf_min, includes_load_hull=includes_load_hull,
                ),
                joint_check,
            ),
        )
        for r, plan in zip(domain.regions, plans, strict=True)
    )


def _solve_quality_window(
    solve: Callable[[float], tuple[RegionalExecution, ...]],
    policy: ComputationQualityPolicy,
) -> tuple[RegionalExecution, ...]:
    def attempt(
        seconds: float,
    ) -> tuple[tuple[RegionalExecution, ...] | UncertifiedIntervalPlan, OptimizationAttempt]:
        try:
            candidates = solve(seconds)
        except UncertifiedIntervalPlan as error:
            cause = error.__cause__
            status = cause.status if isinstance(cause, IntervalNoSolution) else "uncertified"
            return error, OptimizationAttempt(
                budget_seconds=seconds,
                solver_status=status,
                feasible=False,
                budget_exhausted=error.budget_exhausted,
            )
        objectives = [row.solver_objective_cny for row in candidates]
        return candidates, OptimizationAttempt(
            budget_seconds=seconds,
            feasible=True,
            solver_status=candidates[0].solver_stop_reason or "unknown",
            relative_gap=candidates[0].solver_relative_gap,
            objective_cny=sum(value for value in objectives if value is not None)
            if None not in objectives
            else None,
        )

    selected, quality = solve_for_quality(attempt, policy)
    if isinstance(selected, UncertifiedIntervalPlan):
        raise AssessedIntervalPlanFailure(selected, quality) from selected
    return tuple(row.model_copy(update={"optimization_quality": (quality,)}) for row in selected)


def run_cluster_fleet_feedback(
    domain: ClusterSafetyDomain,
    ports: tuple[IntervalNumericalPorts, ...],
    *,
    solver_seconds: float,
    observe: Callable[[int], tuple[ClusterForecast, ...]],
    external: Callable[[int], tuple[ExternalCycle, ...]] | None = None,
    on_window: Callable[[FleetClusterWindow], None] | None = None,
    on_step: Callable[[ClusterSafetyStep], None] | None = None,
    rolling_horizon_intervals: int | None = None,
    quality_policy: ComputationQualityPolicy | None = None,
    trace: ExecutionObserver | None = None,
    controller: ClusterSafetyController | None = None,
    objective: ClusterIntervalObjective | None = None,
    solver: ClusterIntervalSolver | None = None,
    retain_steps: bool = True,
) -> FleetClusterFeedback:
    """Use completed device states for each window and commit each minute jointly."""
    steps = {port.inputs.step_minutes for port in ports}
    total = len(domain.regions[0].forecasts)
    if len(steps) != 1 or any(len(port.domain.forecasts) != total for port in ports):
        raise ValueError("regional solver axes differ from the cluster execution clock")
    if not isfinite(solver_seconds) or solver_seconds <= 0:
        raise ValueError("a positive finite joint solver budget is required")

    step_minutes = steps.pop()
    periods = total // step_minutes
    reference: tuple[RegionalExecution, ...] = ()
    energy_checkpoints: dict[int, dict[str, dict[str, tuple[float, float]]]] = {}
    for port in ports:
        for point in port.inputs.storage_checkpoints:
            energy_checkpoints.setdefault(point.minute, {}).setdefault(port.region, {})[
                point.storage_id
            ] = (
                point.low_mwh,
                point.high_mwh,
            )

    def propose(minute: int, states: tuple[DeviceState, ...]) -> tuple[RegionalExecution, ...]:
        nonlocal reference
        stop_period = None
        terminal_targets = None
        if (
            minute
            and rolling_horizon_intervals is not None
            and (reference or objective is not None)
        ):
            last_checkpoint = max(
                (
                    row.minute
                    for port in ports
                    for row in port.inputs.storage_checkpoints
                    if row.minute > minute
                ),
                default=minute,
            )
            stop = max(
                minute // step_minutes + rolling_horizon_intervals,
                (last_checkpoint + step_minutes - 1) // step_minutes,
            )
            if stop < periods:
                if reference:
                    terminal_targets = tuple(
                        port.reference_targets(plan, stop)
                        for port, plan in zip(ports, reference, strict=True)
                    )
                stop_period = stop

        def solve(seconds: float) -> tuple[RegionalExecution, ...]:
            return coordinate_fleet_window(
                domain,
                ports,
                states,
                minute,
                seconds,
                stop_period=stop_period,
                terminal_targets=terminal_targets,
                trace=trace,
                objective=objective,
                solver=solver,
            )

        plans = (
            _solve_quality_window(solve, quality_policy)
            if quality_policy
            else solve(solver_seconds)
        )
        if minute == 0:
            reference = plans
        return plans

    return run_device_feedback(
        domain,
        update_minutes=step_minutes,
        propose=propose,
        observe=observe,
        external=external,
        on_window=on_window,
        on_step=on_step,
        controller=controller,
        retain_steps=retain_steps,
        scale_rejected_economic=(
            objective if objective is not None and objective.mode == "loss"
            else "regional_cost" if objective is not None and objective.mode == "cost"
            else objective is not None
        ),
        select_loss_options=select_loss_voltage_options,
        energy_checkpoints=energy_checkpoints,
        terminal_energy_bounds={
            port.region: {
                device.id: band
                for device in port.inputs.storage
                if (band := device.terminal_bounds(port.inputs.terminal_energy_tolerance_mwh))
                is not None
            }
            for port in ports
            if port.terminal_targets
        },
    )
