"""Run and project the single-grid fleet execution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from math import hypot
from typing import Literal, Protocol

from pydantic import JsonValue

from ...kernel.observability import ExecutionObserver
from ...modules.dispatch.contracts import ComputationQualityPolicy, SingleEconomicObjective
from ...modules.power_flow.api import (
    DailyLineMeter,
    ExecutionNetworkMonitor,
    certified_ac_loss_bounds,
)
from ...modules.power_flow.contracts import DailyPowerFactorAssessment
from ...modules.studies.contracts import DisturbanceSettings, SamplingStepSeconds
from ..cluster_execution.contracts import RollingProgress
from ..single_execution.api import network_execution_stop, optimized_execution_bill
from ..single_execution.contracts import FleetCheckpoint, SingleExecution, UnifiedExecution
from .contracts import (
    ResearchSimulationRequest,
    ScenarioType,
    SimulationRequestRecord,
    SimulationStage,
)
from .contracts_fleet_execution import FleetExecution
from .contracts_result import (
    ExecutiveSummary,
    SimulationMetadata,
    SimulationResult,
    TimeSeriesPoint,
    TopologyEdge,
    TopologyNode,
    ValidationItem,
)
from .prepared_fleet import FleetProfile
from .profile_rules import fleet_economic_objective, profile_load_events
from .progress import ProgressCallback
from .progress import emit_progress as _emit
from .reference_quality import reference_quality as _reference_quality
from .result_fleet_projection import fleet_unassessed_result, interval_solver_evidence


class RunSingleFleet(Protocol):
    def __call__(
        self,
        profile: FleetProfile,
        *,
        region: str,
        storage_enabled: bool,
        time_limit: float,
        sample_step_seconds: SamplingStepSeconds,
        stage: Callable[[str], None],
        progress: Callable[[int], None] | None,
        live: Callable[[dict[str, JsonValue]], None] | None,
        trace: ExecutionObserver | None,
        disturbance: DisturbanceSettings | None,
        quality_policy: ComputationQualityPolicy | None,
        request_snapshot: dict[str, JsonValue],
        economic_objective: SingleEconomicObjective,
    ) -> FleetExecution: ...


def _safety_validation(proof: UnifiedExecution, region: str, total: int) -> ValidationItem:
    return ValidationItem(
        code="SINGLE_SAFETY_CONTINUATION",
        label="条件安全与备用续接",
        passed=proof.status == "passed",
        scope=region,
        explanation=proof.reason or "按已声明网络、设备和外部输入认证。",
        validation_basis="minute",
        assessment_status=(
            "passed"
            if proof.status == "passed"
            else "violated"
            if proof.status == "assumption_violated"
            else "unknown"
        ),
        actual=len(proof.steps),
        limit=total,
    )


def _cycle_tracking_validation(proof: UnifiedExecution, region: str) -> ValidationItem:
    status = proof.tracking_status
    return ValidationItem(
        code="SINGLE_CYCLE_TRACKING",
        label="周期末 PCC 跟踪",
        passed=status == "passed",
        scope=region,
        validation_basis="minute",
        explanation=(
            "本次没有需要跟踪的固定 PCC 目标。"
            if status == "not_applicable"
            else "按已接纳的目标、响应期限与功率误差带校核。"
            if proof.domain.records_tracking_commitments
            else "按已声明的目标、期限与功率误差带校核。"
        ),
        assessment_status=(
            status if status in ("passed", "not_applicable", "violated") else "not_computed"
        ),
    )


def _energy_validation(
    execution: SingleExecution,
    proof: UnifiedExecution,
    region: str,
    total: int,
    tolerance: float,
) -> tuple[ValidationItem, ...]:
    targets = execution.storage_terminal_targets_mwh
    if not targets:
        return ()
    terminal = execution.last_completed_state
    assert isinstance(terminal, FleetCheckpoint)
    guarantee = proof.hard_task.guarantee
    deviation = (
        max(abs(terminal.storage_energy_by_id_mwh[key] - target) for key, target in targets.items())
        if len(proof.steps) == total
        else None
    )
    met = deviation is not None and deviation <= tolerance
    return (
        ValidationItem(
            code="SINGLE_TASK_CONTINUATION",
            label="储能期末任务续接保证",
            passed=guarantee == "maintained",
            scope=region,
            validation_basis="minute",
            explanation=proof.hard_task.reason
            or "每次接纳指令后，均有覆盖全部已设置期末目标的可执行续接证据。",
            assessment_status=(
                "passed"
                if guarantee == "maintained"
                else "violated"
                if guarantee == "assumption_violated"
                else "unknown"
            ),
        ),
        ValidationItem(
            code="SINGLE_HARD_TASK",
            label="储能期末电量目标",
            passed=met,
            scope=region,
            validation_basis="minute",
            unit="MWh",
            assessment_status="unknown" if deviation is None else "passed" if met else "violated",
            actual=deviation,
            limit=tolerance,
            explanation=(
                "执行尚未到达期末。"
                if deviation is None
                else "取已设置目标的储能实际期末电量与目标的最大偏差。"
            ),
        ),
    )


def _daily_line_validation(daily_pf: DailyPowerFactorAssessment, region: str) -> ValidationItem:
    statuses = {row.status for row in daily_pf.rows}
    if "violated" in statuses:
        status = "violated"
    elif "incomplete" in statuses:
        status = "unknown"
    elif "passed" in statuses:
        status = "passed"
    else:
        status = "not_applicable"
    return ValidationItem(
        code="DAILY_LINE_POWER_FACTOR",
        label="逐线日平均功率因数",
        passed=status == "passed",
        scope=region,
        validation_basis="minute",
        assessment_status=status,
        limit=daily_pf.threshold,
        explanation="按北京时间自然日累计实算有功与无功电量。逐点低于 0.90 的记录作为告警。",
    )


def run_single_fleet(
    request: ResearchSimulationRequest,
    case: FleetProfile,
    progress_callback: ProgressCallback | None,
    live_callback: Callable[[dict[str, JsonValue]], None] | None,
    trace: ExecutionObserver | None,
    *,
    execute: RunSingleFleet,
    timestamp: Callable[[], str],
) -> SimulationResult:
    objective = fleet_economic_objective(case.region.id, request.solver.single_objective)
    if objective == "purchased_energy" and request.solver.single_objective is None:
        request = request.model_copy(
            update={"solver": request.solver.model_copy(update={"single_objective": objective})}
        )
    quality_policy = request.solver.single_quality_policy()
    submitted_case = case
    study = profile_load_events(case.study, request.region, request.events)
    case = replace(case, study=study)
    if request.scenario_type is not ScenarioType.SINGLE_MICROGRID or request.steps != study.periods:
        raise ValueError("fleet profile requires its declared single-grid clock")
    step = study.step_minutes
    total = step * study.periods
    stages = {
        SimulationStage.PREPARING_CASE: (1, "装配已冻结的单微网输入"),
        SimulationStage.SOLVING_OPTIMIZED: (2, "求解多设备参考计划"),
        SimulationStage.VALIDATING: (3, "潮流校核与分钟闭环执行"),
        SimulationStage.SERIALIZING: (4, "整理仿真证据"),
        SimulationStage.SUCCEEDED: (5, "仿真与校核完成"),
    }

    def stage(code: str) -> None:
        state = SimulationStage(code)
        sequence, label = stages[state]
        _emit(progress_callback, state, label, sequence)

    def progress(minute: int) -> None:
        if minute % step == 0:
            _emit(
                progress_callback,
                SimulationStage.VALIDATING,
                "分钟闭环及实际设备状态反馈",
                3,
                rolling=RollingProgress(
                    current_window=minute // step,
                    completed_windows=minute // step,
                    total_windows=study.periods,
                    start_minute=minute - step,
                    end_minute=minute,
                    total_minutes=total,
                    phase="completed",
                ),
            )

    fleet = execute(
        case,
        region=request.region,
        storage_enabled=request.storage_enabled,
        time_limit=quality_policy.solve_seconds[0],
        sample_step_seconds=request.sample_step_seconds,
        stage=stage,
        progress=progress,
        live=live_callback,
        trace=trace,
        disturbance=request.disturbance,
        quality_policy=quality_policy,
        request_snapshot=request.model_dump(mode="json"),
        economic_objective=objective,
    )
    quality_report, quality_checks = _reference_quality(
        quality_policy,
        {"optimization_quality": fleet.reference_quality.get("optimized", ())},
    )
    assert quality_report is not None
    quality_report = quality_report.model_copy(
        update={"rolling_optimizations": fleet.rolling_quality}
    )
    execution = fleet.execution
    proof = execution.unified
    assert proof is not None
    meter = (
        DailyLineMeter(
            study.daily_power_factor_lines,
            proof.domain.network,
            fleet.network.branch_ids,
            study.start,
            total,
        )
        if study.daily_power_factor_lines
        else None
    )
    monitor = ExecutionNetworkMonitor(
        proof.domain.network,
        fleet.network.branch_ids,
        sample_seconds=request.sample_step_seconds,
        power_factor_warning=0.9 if meter else study.min_power_factor,
    )
    bill = optimized_execution_bill(
        execution,
        study.purchase_price,
        step,
        study.storage_throughput_cny_per_mwh,
        submitted_case.billing_inputs(execution.policy.second_inputs, request.events),
        line_meter=meter,
        network_monitor=monitor,
    )
    daily_pf = meter.result() if meter is not None else None
    startup = execution.initial_network.startup if execution.initial_network else None
    initial_stage = (
        "execution"
        if fleet.reference is not None or proof.domain.finite_backup is not None
        else "reference"
        if startup and startup.certified
        else "startup"
    )
    safety = monitor.result(
        total,
        execution.completed_minutes,
        network_execution_stop(execution, initial_stage),
        certification_performed=bool(proof.steps),
    )
    if fleet.reference is None:
        result = fleet_unassessed_result(
            request,
            case.revision,
            step,
            execution,
            fleet.reference_failure or proof.reason,
            generated_at=timestamp(),
            unproven_plan="参考计划" if startup and startup.certified else "",
            ac_assessed=fleet.reference_ac_assessed,
        )
        items = [
            *result.validation_items,
            _safety_validation(proof, request.region, total),
            _cycle_tracking_validation(proof, request.region),
            *quality_checks,
        ]
        summary = result.executive_summary
        if proof.steps:
            items.extend(
                _energy_validation(
                    execution, proof, request.region, total, study.terminal_energy_tolerance_mwh
                )
            )
            if daily_pf is not None:
                items.append(_daily_line_validation(daily_pf, request.region))
            summary = summary.model_copy(
                update={
                    "headline": "有限备用已完成闭环执行，参考计划未获证"
                    if proof.status == "passed"
                    else "有限备用执行中止，见实际校核记录",
                }
            )
            stage("serializing")
        result = result.model_copy(
            update={
                "execution_bill": bill,
                "execution_network": safety,
                "daily_power_factor": daily_pf,
                "computation_quality": quality_report,
                "validation_items": items,
                "executive_summary": summary,
            }
        )
        if proof.steps:
            stage("succeeded")
        return result
    plan, reference_witness = fleet.reference.result, fleet.reference.pq_witness
    assert reference_witness is not None
    domain = proof.domain
    name_by_bus = {n.id: n.name for n in case.region.nodes}
    nodes = [
        TopologyNode(
            id=bus,
            label=name_by_bus[bus],
            kind="pcc" if i == domain.network.slack else "main",
            region=request.region,
        )
        for i, bus in enumerate(fleet.network.bus_ids)
    ]
    edges = [
        TopologyEdge(
            id=key,
            source=domain.network.buses[b.parent],
            target=domain.network.buses[b.child],
            resistance_pu=b.r_pu,
            reactance_pu=b.x_pu,
            capacity_mva=b.rating_mva,
            tap_ratio=b.tap,
            branch_kind="transformer" if kind == "transformer" else "line",
            region=request.region,
        )
        for key, kind, b in zip(
            fleet.network.branch_ids,
            fleet.network.branch_kinds,
            domain.network.branches,
            strict=True,
        )
    ]
    points: list[TimeSeriesPoint] = []
    rows = {
        kind: tuple(r.resource_id for r in domain.devices.resources if r.kind == kind)
        for kind in ("wind", "pv", "storage", "svg")
    }
    start_hour = study.start.hour + study.start.minute / 60 + study.start.second / 3600
    forecast_check = next(c for c in plan.checks if c.code == "FORECAST_AC")
    for t, certificates in enumerate(fleet.reference_network):
        p, q = plan.p_mw[t], plan.q_mvar[t]
        lo = min(v.low for c in certificates for v in c.voltage_bounds)
        hi = max(v.high for c in certificates for v in c.voltage_bounds)
        rating = max(
            (
                x / b.rating_mva
                for c in certificates
                for x, b in zip(c.branch_mva_upper, domain.network.branches, strict=True)
            ),
            default=0.0,
        )
        loss_bounds = (certified_ac_loss_bounds(domain.network, c)[0] for c in certificates)
        mean_loss = sum((bound.low + bound.high) / 2 for bound in loss_bounds) / len(certificates)
        storage = [plan.resource_p_mw[key][t] for key in rows["storage"]]
        points.append(
            TimeSeriesPoint(
                time_hour=start_hour + t * step / 60,
                price_cny_per_mwh=study.purchase_price[t],
                load_mw=sum(study.p_load_mw[t]),
                load_mvar=sum(study.q_load_mvar[t]),
                p_grid_optimized_mw=p,
                q_grid_optimized_mvar=q,
                power_factor=p / hypot(p, q) if hypot(p, q) else 1.0,
                wind_available_mw=sum(d.available_mw[t] for d in study.wind),
                wind_used_mw=sum(plan.resource_p_mw[key][t] for key in rows["wind"]),
                wind_q_mvar=sum(plan.resource_q_mvar[key][t] for key in rows["wind"]),
                pv_available_mw=sum(d.available_mw[t] for d in study.pv),
                pv_used_mw=sum(plan.resource_p_mw[key][t] for key in rows["pv"]),
                storage_charge_mw=sum(-v for v in storage if v < 0),
                storage_discharge_mw=sum(v for v in storage if v > 0),
                storage_energy_mwh=sum(
                    row[t + 1] for row in (plan.storage_energy_by_id_mwh or {}).values()
                ),
                svg_q_mvar=sum(plan.resource_q_mvar[key][t] for key in rows["svg"]),
                minimum_voltage_pu=lo,
                maximum_voltage_pu=hi,
                maximum_line_loading_pu=rating,
                active_loss_mw=mean_loss,
                p_grid_security_floor_mw=domain.network.pcc_min_mw,
                p_grid_security_headroom_mw=p - domain.network.pcc_min_mw,
            )
        )
    assert plan.economic_cost_cny is not None
    reference_cost = plan.economic_cost_cny

    def validation(
        code: str,
        label: str,
        passed: bool,
        text: str,
        *,
        basis: Literal["centralized_reference", "minute"] = "minute",
        actual: bool | int | float | str | None = None,
        limit: bool | int | float | str | None = None,
        missing: Literal["not_computed", "unknown", "violated", "not_applicable"] = "violated",
    ) -> ValidationItem:
        return ValidationItem(
            code=code,
            label=label,
            passed=passed,
            scope=request.region,
            explanation=text,
            validation_basis=basis,
            assessment_status="passed" if passed else missing,
            actual=actual,
            limit=limit,
        )

    admitted_at = {a.start_step for a in proof.target_admissions}
    automatic_windows = sorted(proof.expected_automatic_windows)
    missing_windows = [k for k, _ in automatic_windows if k not in admitted_at]
    admission_detail = "各次滚动计划的接纳及备用缘由见仿真过程。"
    scope = proof.domain.storage_plan_scope
    missing_external = bool(missing_windows and scope and scope.external_pcc_target is not None)
    if missing_windows:
        admission_detail = (
            "第 "
            + "、".join(map(str, missing_windows))
            + (
                " 分钟的外部 PCC 目标未获接纳证书。"
                if missing_external
                else " 分钟缺少目标接纳记录。"
            )
        )
    elif proof.target_admission_status == "not_applicable":
        admission_detail = "本次没有需要接纳固定 PCC 目标的窗口。"
    elif not automatic_windows:
        admission_detail = "设备指令占用控制时段，剩余连续自动时段不足以建立 PCC 跟踪承诺。"
    items = [
        validation(
            "AC_NETWORK",
            "参考计划独立 AC 校核",
            sum(map(len, fleet.reference_network)) == total
            and all(c.certified for row in fleet.reference_network for c in row),
            forecast_check.reason
            + "按各母线预测范围复核固定设备出力，同时校核受电、电压和支路容量。",
            basis="centralized_reference",
            actual=forecast_check.actual,
            limit=forecast_check.limit,
        ),
        validation(
            "SINGLE_UNIFIED_EXECUTION",
            "单微网分钟闭环",
            execution.status == "passed",
            "独立设备状态反馈与安全、跟踪及期末校核。",
            actual=len(proof.steps),
            limit=total,
            missing="violated"
            if execution.status == "violated"
            else "unknown"
            if proof.steps
            else "not_computed",
        ),
        _safety_validation(proof, request.region, total),
        validation(
            "SINGLE_TARGET_ACCEPTANCE",
            "目标接纳",
            proof.target_admission_status == "passed",
            admission_detail,
            actual=sum(x.accepted for x in proof.target_admissions),
            limit=len(automatic_windows),
            missing="not_applicable"
            if proof.target_admission_status == "not_applicable"
            else "violated"
            if proof.target_admission_status == "rejected"
            else "unknown"
            if proof.target_admissions or missing_windows
            else "not_computed",
        ),
        _cycle_tracking_validation(proof, request.region),
    ]
    if daily_pf is not None:
        items.append(_daily_line_validation(daily_pf, request.region))
    path_check = next(c for c in plan.checks if c.code == "NOMINAL_PATH_AC")
    items.insert(
        1,
        validation(
            path_check.code,
            path_check.label,
            path_check.status == "passed",
            path_check.reason,
            basis="centralized_reference",
            actual=path_check.actual,
            limit=path_check.limit,
            missing="unknown",
        ),
    )
    items.extend(
        _energy_validation(
            execution, proof, request.region, total, study.terminal_energy_tolerance_mwh
        )
    )
    items.extend(check for check in quality_checks if check.scope == "optimized")
    if fleet.rolling_quality:
        satisfied = sum(q.status == "satisfied" for q in fleet.rolling_quality.values())
        items.append(
            validation(
                "SINGLE_ROLLING_OPTIMIZATION_QUALITY",
                "滚动规划最优性精度",
                satisfied == len(fleet.rolling_quality),
                "按实际发起的滚动求解记录判定。复用参考计划时沿用原记录。",
                actual=satisfied,
                limit=len(fleet.rolling_quality),
                missing="unknown",
            )
        )
    overall = all(item.passed for item in items if item.assessment_status != "not_applicable")
    stage("serializing")
    result = SimulationResult(
        metadata=SimulationMetadata(
            scenario_type=request.scenario_type,
            region=request.region,
            steps=request.steps,
            dt_hours=step / 60,
            formulation=request.solver.formulation,
            dataset_sha256=case.revision,
            profile_kind="frozen_inventory_profile",
            generated_at=timestamp(),
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        single_execution=execution,
        topology_nodes=nodes,
        topology_edges=edges,
        computation_quality=quality_report,
        execution_bill=bill,
        daily_power_factor=daily_pf,
        execution_network=safety,
        executive_summary=ExecutiveSummary(
            overall_passed=overall,
            headline=(
                "单微网动态规划与执行闭环校核通过"
                if overall
                else "外部 PCC 目标未获证，请查看对应窗口的接纳记录"
                if missing_external
                else "单微网存在未通过的校核项"
            ),
            optimized_economic_cost_cny=None,
            reference_plan_cost_cny=reference_cost,
            optimized_peak_import_mw=max(plan.p_mw),
            total_active_loss_mwh=sum(x.active_loss_mw for x in points) * step / 60,
            minimum_power_factor=min(x.power_factor for x in points),
            minimum_voltage_pu=min(x.minimum_voltage_pu for x in points),
            maximum_voltage_pu=max(x.maximum_voltage_pu for x in points),
        ),
        validation_items=items,
        timeseries=points,
        comparison={},
        solver={
            "success": True,
            "status": plan.solver_stop_reason,
            "planning_model_version": reference_witness.inputs.version,
            "optimized": interval_solver_evidence(plan, reference_witness.inputs.version),
        },
    )
    stage("succeeded")
    return result
