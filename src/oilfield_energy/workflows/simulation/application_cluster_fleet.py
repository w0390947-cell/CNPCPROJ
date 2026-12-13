"""Run and project the cluster fleet execution."""

from __future__ import annotations

from collections.abc import Callable
from math import hypot
from typing import Literal, Protocol

from pydantic import JsonValue

from ...kernel.observability import ExecutionObserver
from ...modules.dispatch.contracts import ComputationQualityPolicy
from ...modules.studies.contracts import (
    ClusterTimeSeriesPoint,
    DisturbanceSettings,
    ScenarioEvent,
    SecondInputPolicy,
)
from ..cluster_execution.api import FleetClusterFeedback, FleetClusterWindow
from ..cluster_execution.contracts import ClusterSafetyDomain, ClusterSafetyStep, RollingProgress
from ..research_case.contracts_fleet import FleetNetworkObjective
from .contracts import (
    ResearchSimulationRequest,
    ScenarioType,
    SimulationRequestRecord,
    SimulationStage,
)
from .contracts_result import (
    ExecutiveSummary,
    SimulationMetadata,
    SimulationResult,
    TopologyEdge,
    TopologyNode,
    ValidationItem,
)
from .prepared_fleet import ClusterFleetProfile, FleetProfile
from .profile_rules import profile_load_events
from .progress import ProgressCallback
from .progress import emit_progress as _emit
from .reference_quality import reference_quality as _reference_quality
from .result_cluster_fleet import FleetLiveEvidence, report_cluster_fleet
from .result_cluster_objectives import report_cluster_objectives
from .result_fleet_projection import fleet_unassessed_result


class RunClusterFleet(Protocol):
    def __call__(
        self,
        profiles: tuple[tuple[str, FleetProfile], ...],
        *,
        import_limit_mw: float,
        min_power_factor: float,
        storage_enabled: bool,
        solver_seconds: float,
        external_policy: SecondInputPolicy,
        startup_generation_fraction: float | None,
        backup_mode: Literal["invariant", "finite_study"],
        network_objective: FleetNetworkObjective | None,
        events: tuple[ScenarioEvent, ...],
        on_initial: Callable[[ClusterSafetyDomain], None] | None,
        on_window: Callable[[FleetClusterWindow], None],
        on_step: Callable[[ClusterSafetyStep], None],
        quality_policy: ComputationQualityPolicy | None,
        trace: ExecutionObserver | None,
    ) -> FleetClusterFeedback: ...


def run_cluster_fleet(
    request: ResearchSimulationRequest,
    profile: ClusterFleetProfile,
    progress: ProgressCallback | None,
    live: Callable[[dict[str, JsonValue]], None] | None = None,
    trace: ExecutionObserver | None = None,
    *,
    execute: RunClusterFleet,
    timestamp: Callable[[], str],
) -> SimulationResult:
    if request.scenario_type is not ScenarioType.CLUSTER_COORDINATION:
        raise ValueError("joint fleet profiles require cluster coordination")
    request.validate_joint_formulation()
    first = profile.profiles[0][1].study
    if first.periods != request.steps:
        raise ValueError("cluster request length differs from the saved profile")
    settings = request.disturbance or DisturbanceSettings()
    sampling = SecondInputPolicy(
        step_seconds=request.sample_step_seconds,
        seed=settings.seed,
        correlation_seconds=settings.correlation_seconds,
        load_fraction=settings.load_fraction,
        renewable_fraction=settings.renewable_fraction,
    )
    _emit(progress, SimulationStage.PREPARING_CASE, "正在装配集群各区域的多设备模型", 1)

    step = first.step_minutes
    total = first.periods * step
    studies = {
        name: profile_load_events(member.study, name, request.events)
        for name, member in profile.profiles
    }
    timeline: list[ClusterTimeSeriesPoint] = []
    hours = first.step_minutes / 60
    horizon = (profile.rolling_horizon_intervals or first.periods) * step
    regional_offers = profile.network_objective is not None and profile.network_objective.coordination == "regional_offers"
    basis: Literal["centralized_reference", "day_ahead"] = "day_ahead" if regional_offers else "centralized_reference"
    offer_details = {
        "method": "regional_offers",
        "solver": "SCIP + HiGHS",
        "optimality_scope": "global_optimality_unproven",
    } if regional_offers else {}
    observer = (
        FleetLiveEvidence(live, tuple(studies), total, step, horizon, sampling, regional_offers=regional_offers)
        if live else None
    )
    quality_policy = ComputationQualityPolicy() if request.solver.quality_policy else None

    def on_window(window: FleetClusterWindow) -> None:
        report(window.start_minute, window.start_minute)
        if window.start_minute == 0 and window.regions:
            plans = window.regions
            origin = first.start.hour + first.start.minute / 60
            timeline.extend(
                ClusterTimeSeriesPoint(
                    time_hour=origin + period * hours,
                    aggregate_load_mw=sum(
                        sum(study.p_load_mw[period]) for study in studies.values()
                    ),
                    aggregate_renewable_mw=sum(
                        plan.resource_p_mw[device.id][period]
                        for plan in plans
                        for device in (*studies[plan.region].wind, *studies[plan.region].pv)
                    ),
                    aggregate_import_mw=sum(plan.p_mw[period] for plan in plans),
                    aggregate_q_mvar=sum(plan.q_mvar[period] for plan in plans),
                    import_limit_mw=profile.import_limit_mw,
                    regional_import_mw={plan.region: plan.p_mw[period] for plan in plans},
                )
                for period in range(first.periods)
            )
            if live:
                live(
                    {
                        "kind": "cluster_reference",
                        "interval_minutes": step,
                        "points": [p.model_dump(mode="json") for p in timeline],
                    }
                )
        if observer:
            observer.window_record(window)

    def on_step(record: ClusterSafetyStep) -> None:
        if observer:
            observer.cycle(record)
        if (record.minute + 1) % 5 == 0:
            report(record.minute, record.minute + 1)

    def report(minute: int, completed: int) -> None:
        start = (minute // first.step_minutes) * first.step_minutes
        _emit(
            progress,
            SimulationStage.VALIDATING,
            f"联合规划与分钟执行（已完成 {completed} / {total} 分钟）",
            3,
            rolling=RollingProgress(
                current_window=start // first.step_minutes + 1,
                completed_windows=completed // first.step_minutes,
                total_windows=first.periods,
                start_minute=start,
                end_minute=start + first.step_minutes,
                total_minutes=total,
                phase="completed" if completed == start + first.step_minutes else "executing",
            ),
        )

    feedback = execute(
        profile.profiles,
        import_limit_mw=profile.import_limit_mw,
        min_power_factor=profile.min_power_factor,
        storage_enabled=request.storage_enabled,
        solver_seconds=request.solver.time_limit_seconds,
        external_policy=sampling,
        startup_generation_fraction=profile.startup_generation_fraction,
        backup_mode=profile.backup_mode,
        network_objective=profile.network_objective,
        events=tuple(request.events),
        on_initial=observer.initial if observer else None,
        on_window=on_window,
        on_step=on_step,
        quality_policy=quality_policy,
        trace=trace,
    )
    execution = report_cluster_fleet(
        feedback,
        update_minutes=first.step_minutes,
        storage_enabled=request.storage_enabled,
        sampling=sampling,
        revision=profile.revision,
        studies=studies,
        rolling_horizon_intervals=profile.rolling_horizon_intervals,
        regional_offers=regional_offers,
    )
    objective_report = (
        report_cluster_objectives(profile.network_objective, feedback, studies)
        if profile.network_objective is not None
        else None
    )
    if not feedback.windows:
        return fleet_unassessed_result(
            request,
            profile.revision,
            first.step_minutes,
            execution,
            feedback.safety.failure,
            generated_at=timestamp(),
        ).model_copy(update={"cluster_objectives": objective_report})
    if not feedback.windows[0].regions:
        window = feedback.windows[0]
        result = fleet_unassessed_result(
            request,
            profile.revision,
            first.step_minutes,
            execution,
            window.failure,
            unproven_plan="区域报价协调参考计划" if regional_offers else "联合参考计划",
            ac_assessed=window.ac_assessed,
            reference_basis=basis,
            generated_at=timestamp(),
        ).model_copy(update={"cluster_objectives": objective_report})
        if regional_offers:
            result = result.model_copy(update={"solver": {**result.solver, **offer_details}})
        if window.failed_quality is not None:
            quality, checks = _reference_quality(
                quality_policy,
                {"optimization_quality": (window.failed_quality,)},
                basis=basis,
            )
            return result.model_copy(
                update={
                    "computation_quality": quality,
                    "validation_items": [*result.validation_items, *checks],
                }
            )
        return result
    plans = feedback.windows[0].regions
    quality_report, quality_checks = _reference_quality(
        quality_policy,
        {"optimization_quality": plans[0].optimization_quality},
        basis=basis,
    )
    voltage = [
        bounds
        for step in feedback.safety.steps
        for trace in step.simulation
        for sample in trace.network
        if sample.status == "certified"
        for bounds in sample.voltage_bounds_pu
    ]
    nodes: list[TopologyNode] = []
    edges: list[TopologyEdge] = []
    for region, (_, saved) in zip(feedback.safety.domain.regions, profile.profiles, strict=True):
        network = region.network
        labels = {bus.id: bus.name for bus in saved.region.nodes}
        nodes.extend(
            TopologyNode(
                id=f"{region.region}/{bus}",
                label=labels[bus],
                kind="pcc" if i == network.slack else "main",
                region=region.region,
            )
            for i, bus in enumerate(network.buses)
        )
        edges.extend(
            TopologyEdge(
                id=f"{region.region}/{network.buses[branch.parent]}:{network.buses[branch.child]}",
                source=f"{region.region}/{network.buses[branch.parent]}",
                target=f"{region.region}/{network.buses[branch.child]}",
                resistance_pu=branch.r_pu,
                reactance_pu=branch.x_pu,
                capacity_mva=branch.rating_mva,
                tap_ratio=branch.tap,
                region=region.region,
            )
            for branch in network.branches
        )
    loss = hours * sum(
        plan.p_mw[t]
        + sum(row[t] for row in plan.resource_p_mw.values())
        - sum(studies[plan.region].p_load_mw[t])
        for plan in plans
        for t in range(first.periods)
    )
    passed = (
        execution.status == "passed"
        and all(w.status == "passed" for w in execution.rolling_updates)
        and all(check.passed for check in quality_checks)
    )
    joint_ac = next(c for c in plans[0].checks if c.code == "JOINT_FORECAST_AC")
    minute_stage = next(stage for stage in execution.stages if stage.stage == "minute")
    minute_checks = [
        ValidationItem(
            code=check.code,
            label=check.label,
            passed=check.status == "passed",
            scope=region.region,
            validation_basis="minute",
            assessment_status=check.status,
            explanation=check.reason,
            actual=check.actual,
            limit=check.limit,
            unit=check.unit,
        )
        for region in minute_stage.regions
        for check in region.checks
        if check.code.startswith("STORAGE_TERMINAL_ENERGY:")
        or check.code in {"P_TRACKING", "Q_TRACKING"}
    ]
    _emit(progress, SimulationStage.SERIALIZING, "正在整理联合执行证据", 4)
    return SimulationResult(
        cluster_objectives=objective_report,
        metadata=SimulationMetadata(
            generated_at=timestamp(),
            scenario_type=request.scenario_type,
            region=request.region,
            steps=first.periods,
            dt_hours=hours,
            formulation=request.solver.formulation,
            dataset_sha256=profile.revision,
            profile_kind="fleet_joint_interval",
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        executive_summary=ExecutiveSummary(
            overall_passed=passed,
            headline=(
                "联合规划与多设备执行完成"
                if passed
                else "联合执行存在越限项目"
                if execution.status == "violated"
                else "联合执行已记录待核项目"
            ),
            optimized_economic_cost_cny=sum(plan.economic_cost_cny or 0 for plan in plans),
            optimized_peak_import_mw=max(p.aggregate_import_mw for p in timeline),
            total_active_loss_mwh=objective_report.reference.active_loss_mwh
            if objective_report and objective_report.reference
            else loss,
            minimum_power_factor=min(
                p.aggregate_import_mw / hypot(p.aggregate_import_mw, p.aggregate_q_mvar)
                if p.aggregate_import_mw or p.aggregate_q_mvar
                else 1.0
                for p in timeline
            ),
            minimum_voltage_pu=min((v.low for v in voltage), default=None),
            maximum_voltage_pu=max((v.high for v in voltage), default=None),
        ),
        computation_quality=quality_report,
        topology_nodes=nodes,
        topology_edges=edges,
        timeseries=[],
        cluster_timeseries=timeline,
        validation_items=[
            ValidationItem(
                code="JOINT_FORECAST_AC",
                label="联合参考计划独立 AC 校核",
                passed=joint_ac.status == "passed",
                scope="cluster",
                validation_basis=basis,
                assessment_status=joint_ac.status,
                actual=joint_ac.actual,
                limit=joint_ac.limit,
                explanation=joint_ac.reason
                + "已按同一分钟核对各区域网络及集群并网点的合计受电功率和功率因数。",
            ),
            ValidationItem(
                code="CLUSTER_FLEET_EXECUTION",
                label="联合计划采用与物理执行",
                passed=passed,
                scope="cluster",
                validation_basis="minute",
                assessment_status="passed"
                if passed
                else "violated"
                if execution.status == "violated"
                else "unknown",
                explanation=feedback.safety.failure or "已记录各区域独立设备状态与联合交流校核。",
            ),
            *minute_checks,
            *quality_checks,
        ],
        solver={
            "method": "joint_interval_dispatch",
            "solver": "SCIP",
            "optimality_scope": "forecast_reserve_planning_model",
            "status": plans[0].solver_stop_reason,
            **offer_details,
        },
        comparison={},
        cluster_execution=execution,
    )
