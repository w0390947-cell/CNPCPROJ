"""Execute declared reference planning, independent AC validation and replay."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import Protocol, TypedDict, cast

import numpy as np

from ...kernel.observability import ExecutionObserver
from ...modules.dispatch.api import assess_reference_economics, build_coordination_calibration
from ...modules.dispatch.contracts import (
    ACCOUNTING_VERSION,
    ComputationQualityPolicy,
    CoordinationNetworkCalibration,
    DispatchCapabilities,
    OptimizationResult,
)
from ...modules.dispatch.contracts_coordination import ADMMConfig
from ...modules.power_flow.api import (
    ExecutionNetworkMonitor,
    assess_cluster_import,
    summarize_cluster_validation,
)
from ...modules.power_flow.contracts import RegionalImport
from ...modules.studies.contracts import (
    ClusterRunInputs,
    CommunicationConfig,
    DisturbanceSettings,
    SamplingStepSeconds,
    ScenarioEvent,
)
from ..cluster_execution.contracts import (
    ClusterExecution,
    ExecutionPolicy,
    RollingProgress,
)
from ..cluster_execution.contracts_coordination import ADMMResult
from ..single_execution.api import network_execution_stop, optimized_execution_bill
from ..single_execution.contracts import (
    SingleBoundaryRequest,
    SingleExecution,
    SingleInputCapture,
    SingleResearchPolicy,
)
from .ac_dispatch_assessment import validate_ac_dispatch
from .application_run import LiveCallback
from .contracts import (
    ResearchSimulationRequest,
    SimulationRequestRecord,
    SimulationStage,
    SolverFormulation,
)
from .contracts_numerical import ProjectCase
from .contracts_result import ExecutiveSummary, SimulationMetadata, SimulationResult, ValidationItem
from .dispatch_assessment import validate_dispatch_result
from .progress import ProgressCallback
from .progress import emit_progress as _emit
from .reference_quality import reference_quality as _reference_quality
from .result_projection import (
    admm_history,
    cluster_plan_points,
    communication_summary,
    planning_validation_items,
    regional_plan_points,
    regional_topology,
)
from .result_projection import (
    combined_topology as _combined_topology,
)
from .scenarios import apply_physical_events


class _TraceOptions(TypedDict, total=False):
    trace: ExecutionObserver


class _SingleObservation(_TraceOptions, total=False):
    live: LiveCallback


class SolveReference(Protocol):
    def __call__(
        self,
        case: ProjectCase,
        names: list[str],
        *,
        formulation: SolverFormulation,
        storage_enabled: bool,
        time_limit_seconds: float,
        quality_policy: ComputationQualityPolicy | None,
        cluster_coordination: bool = False,
        trace: ExecutionObserver | None = None,
    ) -> tuple[OptimizationResult, dict[str, object]]: ...


class SyntheticCase(Protocol):
    def __call__(self, *, steps: int) -> ProjectCase: ...


class SinglePolicy(Protocol):
    def __call__(
        self,
        quality: ComputationQualityPolicy | None,
        *,
        sample_step_seconds: SamplingStepSeconds,
        disturbance: DisturbanceSettings | None,
    ) -> ExecutionPolicy: ...


class PrepareSingleReference(Protocol):
    def __call__(
        self,
        case: ProjectCase,
        region: str,
        *,
        storage_enabled: bool,
        policy: ExecutionPolicy,
    ) -> ProjectCase: ...


class ExecuteSingleReference(Protocol):
    def __call__(
        self,
        case: ProjectCase,
        reference: OptimizationResult,
        region: str,
        *,
        input_capture: SingleInputCapture,
        storage_enabled: bool,
        time_limit_seconds: float,
        packaged_inputs: bool,
        events: list[ScenarioEvent],
        policy: ExecutionPolicy,
        boundary: SingleBoundaryRequest | None,
        research: SingleResearchPolicy | None,
        progress: Callable[[RollingProgress], None],
        live: LiveCallback | None = None,
        trace: ExecutionObserver | None = None,
    ) -> SingleExecution: ...


class CoordinateReference(Protocol):
    def __call__(
        self,
        case: ProjectCase,
        names: Sequence[str],
        /,
        *,
        admm_config: ADMMConfig,
        communication_config: CommunicationConfig,
        loss_calibration: Mapping[str, CoordinationNetworkCalibration],
        storage_enabled: bool,
    ) -> ADMMResult: ...


class ExecuteClusterReference(Protocol):
    def __call__(
        self,
        case: ProjectCase,
        admm: ADMMResult,
        *,
        sample_step_seconds: SamplingStepSeconds,
        disturbance: DisturbanceSettings | None,
        regional_plan_workers: int | None,
        storage_enabled: bool,
        time_limit_seconds: float,
        packaged_inputs: bool,
        events: list[ScenarioEvent],
        admm_config: ADMMConfig,
        live: LiveCallback | None,
        communication_config: CommunicationConfig,
        loss_calibration: Mapping[str, CoordinationNetworkCalibration],
        progress: Callable[[str], None],
        rolling_progress: Callable[[RollingProgress], None],
        trace: ExecutionObserver | None = None,
    ) -> ClusterExecution: ...


@dataclass(frozen=True)
class SingleReferencePorts:
    build_case: SyntheticCase
    solve: SolveReference
    timestamp: Callable[[], str]
    execution_policy: SinglePolicy
    prepare_legacy: PrepareSingleReference
    prepare_joint: PrepareSingleReference
    capture_inputs: Callable[[ProjectCase, ExecutionPolicy, dict[str, object]], SingleInputCapture]
    verify_joint: Callable[[ProjectCase, OptimizationResult, str], dict[str, str | float]]
    execute: ExecuteSingleReference


@dataclass(frozen=True)
class ClusterReferencePorts:
    build_case: SyntheticCase
    solve: SolveReference
    timestamp: Callable[[], str]
    capture_inputs: Callable[[ProjectCase], ClusterRunInputs]
    coordinate: CoordinateReference
    execute: ExecuteClusterReference


def _require_success(label: str, result: OptimizationResult) -> None:
    if not result.success:
        raise RuntimeError(f"{label} failed: status={result.status}, message={result.message}")


def run_single_reference(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None = None,
    *,
    input_case: ProjectCase | None = None,
    live_callback: LiveCallback | None = None,
    trace: ExecutionObserver | None = None,
    ports: SingleReferencePorts,
) -> SimulationResult:
    """运行单微网优化、校核和分钟执行。"""
    quality_policy = (
        request.solver.single_quality_policy()
        if request.solver.quality_policy or request.solver.single_solve_seconds is not None
        else None
    )
    observation: _TraceOptions = {"trace": trace} if trace is not None else {}
    _emit(progress_callback, SimulationStage.PREPARING_CASE, "构造参数化模拟算例", 1)
    case = apply_physical_events(
        input_case if input_case is not None else ports.build_case(steps=request.steps),
        request.events,
    )
    lookup = {microgrid.name: microgrid for microgrid in case.microgrids}
    microgrid = lookup[request.region]
    names = [request.region]

    execution_policy = ports.execution_policy(
        quality_policy,
        sample_step_seconds=request.sample_step_seconds,
        disturbance=request.disturbance,
    )
    prepare_reference = (
        ports.prepare_legacy
        if request.solver.formulation is SolverFormulation.LEGACY_MILP
        else ports.prepare_joint
    )
    optimized_case = prepare_reference(
        case,
        request.region,
        storage_enabled=request.storage_enabled,
        policy=execution_policy,
    )

    input_capture = ports.capture_inputs(
        case,
        execution_policy,
        {
            "request": request.model_dump(mode="json"),
            "packaged_inputs": input_case is None,
            "optimized_planning_case": optimized_case,
        },
    )

    _emit(progress_callback, SimulationStage.SOLVING_OPTIMIZED, "求解单微网优化方案", 2)
    if trace is not None:
        trace.handoff("inputs", "reference", "case_inputs")
    optimized, optimized_details = ports.solve(
        optimized_case,
        names,
        formulation=request.solver.formulation,
        storage_enabled=request.storage_enabled,
        time_limit_seconds=request.solver.time_limit_seconds,
        quality_policy=quality_policy,
        **observation,
    )
    _require_success("single optimized", optimized)
    optimized_details.update(ports.verify_joint(optimized_case, optimized, request.region))

    _emit(progress_callback, SimulationStage.VALIDATING, "执行约束与独立 AC 校核", 3)
    validation = validate_dispatch_result(case, optimized, names)
    if trace is not None:
        trace.handoff("reference", "ac_check", "candidate_plan")
    with trace.span("ac_check") if trace is not None else nullcontext():
        ac_validation = validate_ac_dispatch(case, optimized, names)
    items = planning_validation_items(
        request.region, validation, ac_validation, case.assumptions.pf_min
    )
    comparison = {
        "optimized_peak_import_mw": float(cast(float, optimized.cluster["peak_import_mw"])),
    }
    quality_report, quality_checks = _reference_quality(quality_policy, optimized_details)
    items.extend(quality_checks)
    if all(c.passed for c in quality_checks):
        if trace is not None:
            trace.handoff("reference", "execution", "reference_plan")
        execution_observation: _SingleObservation = {**observation}
        if live_callback is not None:
            execution_observation["live"] = live_callback
        execution = ports.execute(
            case,
            optimized,
            request.region,
            input_capture=input_capture,
            storage_enabled=request.storage_enabled,
            time_limit_seconds=request.solver.time_limit_seconds,
            packaged_inputs=input_case is None,
            events=request.events,
            policy=execution_policy,
            boundary=request.single_boundary,
            research=request.single_research,
            **execution_observation,
            progress=lambda observation: _emit(
                progress_callback,
                SimulationStage.VALIDATING,
                "独立单微电网：动态规划、连续执行与实际状态反馈",
                3,
                rolling=observation,
            ),
        )
    else:
        execution = SingleExecution(
            version="single-execution-v9",
            region=request.region,
            status="not_computed",
            reason="参考规划质量未通过，未采用为执行初始条件",
            storage_enabled=request.storage_enabled,
            policy=execution_policy,
            input_record=input_capture.record,
            total_minutes=round(len(case.time_hours) * case.assumptions.dt_hours * 60),
        )
    items.append(
        ValidationItem(
            code="SINGLE_UNIFIED_EXECUTION",
            label="独立单微电网统一规划与执行闭环",
            passed=execution.status == "passed",
            assessment_status=execution.status,
            scope=request.region,
            validation_basis="minute",
            actual=execution.completed_minutes,
            limit=execution.total_minutes,
            unit="min",
            explanation=execution.reason
            or (
                "统一经济优化、安全监督、备用续接与反馈执行；安全证书覆盖声明模型和扰动边界，跟踪结论按周期末证据单独判定；启动前过渡未评估"
                if execution.unified is not None
                else "参考规划质量未通过，未启动统一执行"
            ),
        )
    )
    if execution.unified is not None:
        proof = execution.unified
        items.extend(
            (
                ValidationItem(
                    code="SINGLE_HARD_TASK",
                    label="硬任务可行续接与期限完成",
                    passed=proof.hard_task.guarantee in ("maintained", "not_required")
                    and proof.hard_task.outcome in ("met", "not_required"),
                    assessment_status="passed"
                    if proof.hard_task.guarantee in ("maintained", "not_required")
                    and proof.hard_task.outcome in ("met", "not_required")
                    else "violated"
                    if proof.hard_task.outcome == "missed"
                    else "unknown",
                    scope=request.region,
                    validation_basis="minute",
                    explanation=proof.hard_task.reason
                    or "原始储能任务区间与绝对期限保持不变；每次接纳策略均保留完成硬任务的安全续接。保证状态与实际期限结果分别记录。",
                ),
                ValidationItem(
                    code="SINGLE_TARGET_ACCEPTANCE",
                    label="目标接受与有限区间跟踪证书",
                    passed=proof.target_admission_status == "passed",
                    assessment_status="passed"
                    if proof.target_admission_status == "passed"
                    else "violated"
                    if proof.target_admission_status == "rejected"
                    else "unknown"
                    if proof.target_admissions
                    else "not_computed",
                    scope=request.region,
                    validation_basis="minute",
                    actual=sum(a.accepted for a in proof.target_admissions),
                    limit=len(range(0, proof.requested_steps, proof.update_steps)),
                    unit="target",
                    explanation="内部目标下发前检查可达性、包络内反馈跟踪及安全续接；外部目标不改写。拒绝目标单独保留，不能计为通过。",
                ),
                ValidationItem(
                    code="SINGLE_SAFETY_CONTINUATION",
                    label="条件安全与备用续接",
                    passed=proof.status == "passed",
                    assessment_status="passed"
                    if proof.status == "passed"
                    else "violated"
                    if proof.status == "assumption_violated"
                    else "unknown",
                    scope=request.region,
                    validation_basis="minute",
                    actual=len(proof.steps),
                    limit=proof.requested_steps,
                    unit="min",
                    explanation=proof.reason
                    or "在预测边界、固定权限及声明响应模型内，对实际执行命令和可续接尾部逐一校核。",
                ),
                ValidationItem(
                    code="SINGLE_CYCLE_TRACKING",
                    label="响应期限后的周期末 PCC 跟踪",
                    passed=proof.tracking_status == "passed",
                    assessment_status="passed"
                    if proof.tracking_status == "passed"
                    else "violated"
                    if proof.tracking_status == "violated"
                    else "not_computed",
                    scope=request.region,
                    validation_basis="minute",
                    explanation="按请求目标和保留的响应期限判定；安全备用动作不自动获得跟踪通过结论。",
                ),
            )
        )
    overall_passed = bool(
        validation["passed"] and ac_validation["passed"] and all(item.passed for item in items)
    )

    _emit(progress_callback, SimulationStage.SERIALIZING, "整理网页结构化结果", 4)
    nodes, edges = regional_topology(microgrid)
    points = regional_plan_points(case, microgrid, optimized)
    local = validation["microgrids"][request.region]
    monitor = None
    if execution.unified is not None:
        monitor = ExecutionNetworkMonitor(
            execution.unified.domain.network,
            tuple(edge.id for edge in edges),
            sample_seconds=request.sample_step_seconds,
            power_factor_warning=case.assumptions.pf_min,
        )
    bill = optimized_execution_bill(
        execution,
        tuple(float(p) for p in case.price_cny_per_mwh),
        round(case.assumptions.dt_hours * 60),
        case.assumptions.storage_degradation_cny_per_mwh,
        network_monitor=monitor,
    )
    safety = (
        monitor.result(
            execution.total_minutes,
            execution.completed_minutes,
            network_execution_stop(execution, "execution"),
            certification_performed=bool(execution.unified.steps),
        )
        if monitor is not None and execution.unified is not None
        else None
    )
    result = SimulationResult(
        computation_quality=quality_report,
        single_execution=execution,
        execution_bill=bill,
        execution_network=safety,
        economic_accounting_version=ACCOUNTING_VERSION,
        metadata=SimulationMetadata(
            dataset_sha256=case.dataset_sha256,
            profile_kind=case.profile_kind,
            generated_at=ports.timestamp(),
            scenario_type=request.scenario_type,
            region=request.region,
            steps=request.steps,
            dt_hours=case.assumptions.dt_hours,
            formulation=request.solver.formulation,
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        executive_summary=ExecutiveSummary(
            overall_passed=overall_passed,
            headline="单微电网动态规划与执行闭环校核通过"
            if overall_passed
            else "单微电网存在未通过的校核项",
            optimized_economic_cost_cny=None,
            reference_plan_cost_cny=float(cast(float, optimized.cluster["economic_cost_cny"])),
            optimized_peak_import_mw=float(cast(float, optimized.cluster["peak_import_mw"])),
            total_active_loss_mwh=float(cast(float, optimized.cluster["total_active_loss_mwh"])),
            minimum_power_factor=float(local["minimum_power_factor"]),
            minimum_voltage_pu=float(local["minimum_voltage_pu"]),
            maximum_voltage_pu=float(local["maximum_voltage_pu"]),
        ),
        topology_nodes=nodes,
        topology_edges=edges,
        validation_items=items,
        comparison=comparison,
        solver={
            "success": optimized.success,
            "status": optimized.status,
            "message": optimized.message,
            "mip_gap": optimized.mip_gap,
            "model_size": optimized.model_size,
            "planning_model_version": optimized_details.get("planning_model_version"),
            "optimized": optimized_details,
        },
        timeseries=points,
    )
    _emit(progress_callback, SimulationStage.SUCCEEDED, "仿真与校核完成", 5)
    return result


def run_cluster_reference(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None,
    *,
    input_case: ProjectCase | None = None,
    live_callback: LiveCallback | None = None,
    trace: ExecutionObserver | None = None,
    ports: ClusterReferencePorts,
) -> SimulationResult:
    quality_policy = ComputationQualityPolicy() if request.solver.quality_policy else None
    admm_config = ADMMConfig(
        max_iterations=request.admm_max_iterations,
        quality_policy=quality_policy,
        network_model="branch-flow-socp-v1",
    )
    observation: _TraceOptions = {"trace": trace} if trace is not None else {}
    _emit(progress_callback, SimulationStage.PREPARING_CASE, "构造集群参数化模拟算例", 1)
    case = apply_physical_events(
        input_case if input_case is not None else ports.build_case(steps=request.steps),
        request.events,
    )
    cluster_inputs = ports.capture_inputs(case) if request.patent2_case is None else None
    if live_callback is not None and cluster_inputs is not None:
        live_callback(
            {
                "kind": "cluster_run_inputs",
                "inputs": cluster_inputs.model_dump(mode="json"),
            }
        )
    names = [microgrid.name for microgrid in case.microgrids]
    lookup = {microgrid.name: microgrid for microgrid in case.microgrids}
    capabilities = DispatchCapabilities(storage_enabled=request.storage_enabled)

    _emit(progress_callback, SimulationStage.SOLVING_OPTIMIZED, "求解集中式参考与分布式协调", 2)
    if trace is not None:
        trace.handoff("inputs", "reference", "case_inputs")
    optimized, optimized_details = ports.solve(
        case,
        names,
        formulation=request.solver.formulation,
        storage_enabled=capabilities.storage_enabled,
        time_limit_seconds=request.solver.time_limit_seconds,
        cluster_coordination=True,
        quality_policy=quality_policy,
        **observation,
    )
    _require_success("cluster optimized", optimized)
    loss_calibration = {
        name: build_coordination_calibration(
            p_loss_mw=cast(Iterable[float], optimized.microgrids[name]["loss_mw"]),
            q_loss_mvar=cast(Iterable[float], optimized.microgrids[name]["reactive_loss_mvar"]),
            shunt_nominal_mvar_by_bus=cast(
                Mapping[str, float] | None,
                optimized.microgrids[name].get("fixed_shunt_q_nominal_mvar_by_bus"),
            ),
            shunt_q_mvar_by_bus=cast(
                Mapping[str, Iterable[float]] | None,
                optimized.microgrids[name].get("fixed_shunt_q_mvar_by_bus"),
            ),
        )
        for name in names
    }
    communication_config = CommunicationConfig()
    if trace is not None:
        trace.handoff("reference", "admm", "reference_calibration")
    with trace.span("admm") if trace is not None else nullcontext():
        admm = ports.coordinate(
            case,
            names,
            admm_config=admm_config,
            communication_config=communication_config,
            loss_calibration=loss_calibration,
            storage_enabled=capabilities.storage_enabled,
        )

    _emit(progress_callback, SimulationStage.VALIDATING, "执行集群约束与独立 AC 校核", 3)
    comparison = {
        "optimized_economic_cost_cny": float(cast(float, optimized.cluster["economic_cost_cny"])),
        "optimized_peak_import_mw": float(cast(float, optimized.cluster["peak_import_mw"])),
    }
    validation = validate_dispatch_result(case, optimized, names)
    if trace is not None:
        trace.handoff("reference", "ac_check", "candidate_plan")
    with trace.span("ac_check") if trace is not None else nullcontext():
        ac_validation = validate_ac_dispatch(case, optimized, names)
    items = [
        item.model_copy(update={"validation_basis": "centralized_reference"})
        for name in names
        for item in planning_validation_items(
            name, validation, ac_validation, case.assumptions.pf_min
        )
    ]
    quality_report, quality_checks = _reference_quality(
        quality_policy,
        optimized_details,
        admm.quality_budgets,
    )
    items.extend(quality_checks)
    plan_times = tuple(float(t * 60) for t in case.time_hours)
    reference_limit = assess_cluster_import(
        stage="admm_reference",
        expected_regions=names,
        trajectories=tuple(
            RegionalImport(
                name,
                plan_times,
                tuple(float(v) for v in admm.p_references_mw[name]),
                (bool(admm.converged),) * len(plan_times),
            )
            for name in names
        ),
        limit_mw=case.cluster_import_limit_mw,
    )
    centralized_limit = assess_cluster_import(
        stage="centralized_reference",
        expected_regions=names,
        trajectories=tuple(
            RegionalImport(
                name,
                plan_times,
                tuple(map(float, cast(Iterable[float], optimized.microgrids[name]["p_grid_mw"]))),
                (bool(ac_validation["passed"]),) * len(plan_times),
            )
            for name in names
        ),
        limit_mw=case.cluster_import_limit_mw,
    )
    if trace is not None:
        trace.handoff("admm", "execution", "reference_plan")
    reference_points = cluster_plan_points(
        case,
        names,
        np.sum([admm.schedules[name].renewable_used_mw for name in names], axis=0),
        admm.aggregate_import_mw,
        admm.aggregate_q_mvar,
        admm.p_references_mw,
    )
    if live_callback is not None:
        live_callback(
            {
                "kind": "cluster_reference",
                "interval_minutes": case.assumptions.dt_hours * 60,
                "points": [p.model_dump(mode="json") for p in reference_points],
            }
        )
    execution = ports.execute(
        case,
        admm,
        sample_step_seconds=request.sample_step_seconds,
        disturbance=request.disturbance,
        regional_plan_workers=request.regional_plan_workers,
        storage_enabled=capabilities.storage_enabled,
        time_limit_seconds=request.solver.time_limit_seconds,
        packaged_inputs=input_case is None,
        events=request.events,
        admm_config=admm_config,
        live=live_callback,
        **observation,
        communication_config=communication_config,
        loss_calibration=loss_calibration,
        progress=lambda label: _emit(progress_callback, SimulationStage.VALIDATING, label, 3),
        rolling_progress=lambda observation: _emit(
            progress_callback,
            SimulationStage.VALIDATING,
            {
                "preparing": "滚动协调：更新目标并校核设备计划",
                "executing": "滚动执行：计算设备响应并反馈电量",
                "completed": "滚动窗口执行与反馈完成",
                "stopped": "滚动计算已中止，正在整理已有校核证据",
            }[observation.phase],
            3,
            rolling=observation,
        ),
    )
    cluster_validation = summarize_cluster_validation(
        (
            centralized_limit,
            reference_limit,
            *(stage.cluster_import for stage in execution.stages),
        ),
        scope="hierarchical_execution",
    )
    cluster_limit_passed = cluster_validation.assessed_scope_status == "passed"
    items.append(
        ValidationItem(
            code="CLUSTER_IMPORT_LIMIT",
            label="集群受电通道容量",
            passed=reference_limit.status == "passed",
            actual=reference_limit.peak_import_mw,
            limit=float(case.cluster_import_limit_mw),
            unit="MW",
            scope="cluster",
            explanation="三区域协调参考的总受电功率不超过集群通道上限",
            validation_basis="admm_reference",
        )
    )
    items.append(
        ValidationItem(
            code="ADMM_CONVERGENCE",
            label="分布式协调收敛",
            passed=bool(admm.converged),
            actual=admm.stop_reason,
            limit="residual_tolerances_met",
            scope="cluster",
            explanation="ADMM 原始残差和对偶残差连续满足收敛容差",
            validation_basis="admm_reference",
        )
    )
    stage_labels = {"day_ahead": "日前落实", "intraday": "日内更新", "minute": "分钟响应"}
    for stage in execution.stages:
        label = stage_labels[stage.stage]
        items.append(
            ValidationItem(
                code=f"EXECUTION_{stage.stage.upper()}",
                label=f"{label}综合校核",
                passed=stage.status == "passed",
                actual=stage.status,
                limit="passed",
                scope="cluster",
                validation_basis=stage.stage,
                assessment_status=stage.status,
                explanation=stage.reason
                or f"{label}：区域设备、网络、目标跟踪与集群受电联合校核；模拟执行。",
            )
        )
        items.append(
            ValidationItem(
                code=f"EXECUTION_IMPORT_{stage.stage.upper()}",
                label=f"{label}集群受电通道",
                passed=stage.cluster_import.status == "passed",
                actual=stage.cluster_import.peak_import_mw,
                limit=stage.cluster_import.limit_mw,
                unit="MW",
                scope="cluster",
                validation_basis=stage.stage,
                assessment_status=stage.cluster_import.status,
                explanation="按各区域落实后的同步受电功率重新汇总，未采用 ADMM 目标值替代。",
            )
        )
        for region in stage.regions:
            if not region.checks:
                items.append(
                    ValidationItem(
                        code=f"EXECUTION_{stage.stage.upper()}_UNAVAILABLE",
                        label=f"{label}执行证据",
                        passed=False,
                        actual=region.status,
                        scope=region.region,
                        validation_basis=stage.stage,
                        assessment_status=region.status,
                        explanation=region.reason,
                    )
                )
            for check in region.checks:
                items.append(
                    ValidationItem(
                        code=f"{stage.stage.upper()}_{check.code}",
                        label=f"{label} · {check.label}",
                        passed=check.status == "passed",
                        actual=check.actual,
                        limit=check.limit,
                        unit=check.unit,
                        scope=region.region,
                        validation_basis=stage.stage,
                        assessment_status=check.status,
                        explanation=(
                            check.reason
                            or region.reason
                            or "基于本阶段区域计划或模拟设备响应校核。"
                        )
                        + (
                            f" 实际 {check.actual:.6g} {check.unit}，上限 {check.limit:.6g} {check.unit}。"
                            if check.actual is not None and check.limit is not None
                            else ""
                        ),
                    )
                )
    overall_passed = bool(
        validation["passed"]
        and ac_validation["passed"]
        and admm.converged
        and cluster_limit_passed
        and execution.status == "passed"
        and all(item.passed for item in items)
    )

    _emit(progress_callback, SimulationStage.SERIALIZING, "整理集群协调与通信轨迹", 4)
    nodes, edges = _combined_topology(case, names)
    chosen_region = lookup[request.region]
    points = regional_plan_points(case, chosen_region, optimized)
    surrogate_objective = float(
        sum(schedule.local_objective_cny for schedule in admm.schedules.values())
    )
    centralized_cost = float(cast(float, optimized.cluster["economic_cost_cny"]))
    regional_costs = [
        cost for schedule in admm.schedules.values() if (cost := schedule.economic_cost) is not None
    ]
    if len(regional_costs) != len(admm.schedules):
        raise ValueError("ADMM reference is missing versioned economic accounting")
    reference_economics = assess_reference_economics(
        regional_costs,
        centralized_economic_cost_cny=centralized_cost,
        surrogate_objective_cny=surrogate_objective,
        converged=admm.converged,
    )
    realization_costs = [r.economic_cost_cny for r in execution.stages[0].regions]
    available_costs = [cost for cost in realization_costs if cost is not None]
    reference_economics = replace(
        reference_economics,
        realized_regional_economic_cost_cny=sum(available_costs)
        if len(available_costs) == len(names)
        else None,
        realization_status="computed"
        if len(available_costs) == len(names)
        else "unavailable"
        if admm.converged
        else "not_computed",
    )
    normalized_comparison = dict(comparison)
    normalized_comparison.update(
        {
            "admm_iterations": float(admm.iterations),
            "admm_coordination_updates": float(admm.coordination_updates),
            # Compatibility aliases now use the same declared economic formula.
            # The typed assessment labels their aggregate surrogate scope explicitly.
            "distributed_reference_cost_cny": reference_economics.reference.economic_cost_cny,
            "distributed_surrogate_objective_cny": surrogate_objective,
        }
    )
    if reference_economics.gap_percent is not None:
        normalized_comparison["distributed_reference_cost_gap_percent"] = (
            reference_economics.gap_percent
        )
    scenario_label = f"{len(names)} 区域集群协调"
    result = SimulationResult(
        computation_quality=quality_report,
        cluster_inputs=cluster_inputs,
        reference_economics=reference_economics,
        cluster_validation=cluster_validation,
        cluster_execution=execution,
        coordination_snapshot=admm.coordination_snapshot,
        economic_accounting_version=ACCOUNTING_VERSION,
        metadata=SimulationMetadata(
            dataset_sha256=case.dataset_sha256,
            profile_kind=case.profile_kind,
            generated_at=ports.timestamp(),
            scenario_type=request.scenario_type,
            region=",".join(names),
            steps=request.steps,
            dt_hours=case.assumptions.dt_hours,
            formulation=request.solver.formulation,
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        executive_summary=ExecutiveSummary(
            overall_passed=overall_passed,
            headline=f"{scenario_label}：协调计划、日内与分钟级模拟执行校核通过"
            if overall_passed
            else f"{scenario_label}存在未通过项",
            optimized_economic_cost_cny=float(comparison["optimized_economic_cost_cny"]),
            optimized_peak_import_mw=float(comparison["optimized_peak_import_mw"]),
            total_active_loss_mwh=float(cast(float, optimized.cluster["total_active_loss_mwh"])),
            minimum_power_factor=float(
                min(validation["microgrids"][name]["minimum_power_factor"] for name in names)
            ),
            minimum_voltage_pu=float(
                min(validation["microgrids"][name]["minimum_voltage_pu"] for name in names)
            ),
            maximum_voltage_pu=float(
                max(validation["microgrids"][name]["maximum_voltage_pu"] for name in names)
            ),
        ),
        topology_nodes=nodes,
        topology_edges=edges,
        validation_items=items,
        comparison={key: float(value) for key, value in normalized_comparison.items()},
        solver={
            "success": optimized.success and admm.converged,
            "status": optimized.status,
            "message": optimized.message,
            "mip_gap": optimized.mip_gap,
            "model_size": optimized.model_size,
            "optimized": optimized_details,
            "admm_stop_reason": admm.stop_reason,
        },
        timeseries=points,
        cluster_timeseries=reference_points,
        admm_history=admm_history(admm.history),
        communication=communication_summary(admm.communication),
    )
    _emit(progress_callback, SimulationStage.SUCCEEDED, "仿真与校核完成", 5)
    return result
