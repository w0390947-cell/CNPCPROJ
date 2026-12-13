"""Project existing fleet evidence and explicit unassessed boundaries for display."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from oilfield_energy.modules.resources.contracts import DeviceState, MultiDeviceState
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterExecution,
    RegionalExecution,
)
from oilfield_energy.workflows.research_case.contracts import StorageEnergyEvent
from oilfield_energy.workflows.single_execution.contracts import SingleExecution, UnifiedExecution

from .contracts import ResearchSimulationRequest, SimulationRequestRecord
from .contracts_result import (
    ExecutiveSummary,
    SimulationMetadata,
    SimulationResult,
    StorageEnergyEventResult,
    ValidationItem,
)
from .prepared_fleet import FleetProfile


@dataclass(frozen=True)
class StorageEnergyReportingInput:
    region: str
    events: tuple[StorageEnergyEvent, ...] | None
    device_names: Mapping[str, str]
    completed_energy: tuple[dict[str, float], ...]


def interval_solver_evidence(plan: RegionalExecution, version: str) -> dict[str, JsonValue]:
    evidence: dict[str, JsonValue] = {
        "status": plan.solver_stop_reason,
        "relative_gap": plan.solver_relative_gap,
        "model_objective_cny": plan.solver_objective_cny,
        "model_lower_bound_cny": plan.solver_lower_bound_cny,
        "planning_model_version": version,
    }
    attempts: list[JsonValue] = [
        check.model_dump(mode="json") for check in plan.checks if check.code == "PF_REPLAN"
    ]
    if attempts:
        evidence["pf_recovery"] = attempts
    evidence["optimality_scope"] = (
        "tightened_planning_model" if attempts else "forecast_reserve_planning_model"
    )
    evidence["forecast_checks"] = [
        c.model_dump(mode="json")
        for c in plan.checks
        if c.code in {"FORECAST_REPLAN", "FORECAST_AC", "NOMINAL_PATH_AC"}
    ]
    return evidence


def fleet_unassessed_result(
    request: ResearchSimulationRequest,
    revision: str,
    step_minutes: int,
    execution: SingleExecution | ClusterExecution,
    reason: str,
    *,
    generated_at: str,
    unproven_plan: str = "",
    ac_assessed: bool = True,
    reference_basis: Literal["centralized_reference", "day_ahead"] = "centralized_reference",
) -> SimulationResult:
    single = isinstance(execution, SingleExecution)
    if isinstance(execution, SingleExecution):
        assessment = execution.initial_network.startup if execution.initial_network else None
        certified = assessment is not None and assessment.certified
    else:
        certified = execution.safety is not None and all(
            r.startup is not None and r.startup.certified for r in execution.safety.domain.regions
        )
    headline = "初态校核通过，后续执行条件未获确认" if certified else "第 0 分钟未通过启动校核"
    scope = "single" if single else "cluster"
    checks = [
        ValidationItem(
            code="FLEET_STARTUP",
            label="初始状态与启动校核",
            passed=certified,
            scope=scope,
            assessment_status="passed" if certified else "unknown",
            explanation="初始状态通过独立交流校核。" if certified else reason,
        )
    ]
    solver: dict[str, JsonValue] = {"status": "not_started"}
    if unproven_plan:
        headline = f"{unproven_plan}未取得通过校核的方案"
        if not ac_assessed:
            checks.append(
                ValidationItem(
                    code="REFERENCE_PLAN",
                    label=f"{unproven_plan}求解",
                    passed=False,
                    scope=scope,
                    validation_basis=reference_basis,
                    assessment_status="unknown",
                    explanation=reason,
                )
            )
        checks.append(
            ValidationItem(
                code="AC_NETWORK" if single else "JOINT_FORECAST_AC",
                label=f"{unproven_plan}独立 AC 校核",
                passed=False,
                scope=scope,
                validation_basis=reference_basis,
                assessment_status="unknown" if ac_assessed else "not_computed",
                explanation=reason if ac_assessed else "求解未取得候选计划，未执行独立 AC 校核。",
            )
        )
        solver = {"success": False, "status": "unknown", "message": reason}
    elif certified:
        checks.append(
            ValidationItem(
                code="FLEET_EXECUTION",
                label="执行条件校核",
                passed=False,
                scope=scope,
                assessment_status="unknown",
                explanation=reason,
            )
        )
    return SimulationResult(
        metadata=SimulationMetadata(
            generated_at=generated_at,
            scenario_type=request.scenario_type,
            region=request.region,
            steps=request.steps,
            dt_hours=step_minutes / 60,
            formulation=request.solver.formulation,
            dataset_sha256=revision,
            profile_kind="frozen_inventory_profile" if single else "fleet_joint_interval",
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        executive_summary=ExecutiveSummary(
            overall_passed=False,
            headline=headline,
            optimized_economic_cost_cny=None,
            optimized_peak_import_mw=None,
            total_active_loss_mwh=None,
            minimum_power_factor=None,
            minimum_voltage_pu=None,
            maximum_voltage_pu=None,
        ),
        single_execution=execution if single else None,
        cluster_execution=None if single else execution,
        topology_nodes=[],
        topology_edges=[],
        timeseries=[],
        comparison={},
        solver=solver,
        validation_items=checks,
    )


def with_storage_energy_results(
    result: SimulationResult,
    sources: Iterable[StorageEnergyReportingInput],
) -> SimulationResult:
    checks: list[ValidationItem] = []
    rows: list[StorageEnergyEventResult] = []
    recorded = False
    for source in sources:
        if source.events is None:
            continue
        recorded = True
        for event in source.events:
            actual, outcome = event.assess(source.completed_energy)
            row = StorageEnergyEventResult(
                event_id=event.event_id,
                region=source.region,
                device_id=event.device_id,
                device_name=source.device_names[event.device_id],
                deadline_minute=event.deadline_minute,
                target_mwh=event.target_mwh,
                tolerance_mwh=event.tolerance_mwh,
                actual_mwh=actual,
                status=outcome,
            )
            rows.append(row)
            if result.local_operation is None:
                met = outcome == "met"
                checks.append(
                    ValidationItem(
                        code=f"STORAGE_ENERGY_EVENT:{row.event_id}",
                        label=f"{row.device_name}储能电量目标",
                        passed=met,
                        scope=source.region,
                        actual=actual,
                        unit="MWh",
                        validation_basis="minute",
                        assessment_status="unknown"
                        if actual is None
                        else "passed"
                        if met
                        else "violated",
                        explanation=f"第 {row.deadline_minute} 分钟结束时目标为 {row.target_mwh:g} ± {row.tolerance_mwh:g} MWh。",
                    )
                )
    if not recorded:
        return result
    summary = result.executive_summary
    if any(not check.passed for check in checks):
        summary = summary.model_copy(
            update={
                "overall_passed": False,
                "headline": summary.headline + "，储能电量事件未全部完成",
            }
        )
    return result.model_copy(
        update={
            "storage_energy_event_results": tuple(rows),
            "executive_summary": summary,
            "validation_items": [*result.validation_items, *checks],
        }
    )


def with_uncomputed_tie_flows(
    result: SimulationResult, tie_names: tuple[str, ...]
) -> SimulationResult:
    if tie_names and result.local_operation is None:
        reason = (
            "按各区域并网点合计计算。以下跨区联络线仅登记端点，缺运行方式和电气参数："
            + "、".join(tie_names)
        )
        check = ValidationItem(
            code="INTERREGION_TIE_FLOW",
            label="跨区联络线潮流与容量",
            passed=False,
            scope="cluster",
            assessment_status="not_computed",
            validation_basis="minute",
            explanation=reason,
        )
        summary = result.executive_summary.model_copy(
            update={
                "overall_passed": False,
                "headline": result.executive_summary.headline + "；跨区联络线待校核",
            }
        )
        return result.model_copy(
            update={
                "validation_items": [*result.validation_items, check],
                "executive_summary": summary,
            }
        )
    return result


def project_storage_energy(
    result: SimulationResult,
    profiles: tuple[tuple[str, FleetProfile, tuple[dict[str, float], ...]], ...],
) -> SimulationResult:
    return with_storage_energy_results(
        result,
        (
            StorageEnergyReportingInput(
                name,
                profile.energy_events(),
                {device.id: device.name for device in profile.region.resources},
                states,
            )
            for name, profile, states in profiles
            if profile.storage_energy_events is not None
        ),
    )


def _energy(state: DeviceState) -> dict[str, float]:
    return state.storage_energy_mwh if isinstance(state, MultiDeviceState) else {}


def single_energy_history(execution: SingleExecution | None) -> tuple[dict[str, float], ...]:
    return completed_storage_energy(execution.unified) if execution and execution.unified else ()


def completed_storage_energy(proof: UnifiedExecution) -> tuple[dict[str, float], ...]:
    return tuple(_energy(step.after) for step in proof.steps)


def cluster_energy_history(
    execution: ClusterExecution | None,
) -> dict[str, tuple[dict[str, float], ...]]:
    safety = execution.safety if execution else None
    if safety is None:
        return {}
    return {
        region.region: tuple(_energy(step.after[index]) for step in safety.steps)
        for index, region in enumerate(safety.domain.regions)
    }
