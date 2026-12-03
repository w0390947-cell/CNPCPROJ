"""Read historical interval results through the current result view contract."""

import json
from math import hypot
from pydantic import ValidationError

from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile
from oilfield_energy.workflows.single_execution.api import optimized_execution_bill
from oilfield_energy.workflows.research_case.contracts_hour import (
    FrozenHourRun,
    HourStudyInput,
    HourStudyResult,
)
from oilfield_energy.workflows.single_execution.contracts import (
    ExecutionBill,
    SingleExecution,
    SingleInputRecord,
)

from .research_case import resolve_hour_network
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.contracts import ExecutionPolicy


def archived_execution_bill(execution: SingleExecution) -> ExecutionBill | None:
    """Price stored paths only when the original execution tariff is identifiable."""
    unified = execution.unified
    if unified is None:
        return None
    domain = unified.domain
    if domain.economic_rates is not None and len(domain.economic_prices_cny_per_mwh) == execution.total_minutes:
        return optimized_execution_bill(execution, domain.economic_prices_cny_per_mwh, 1,
                                        domain.economic_rates.storage_throughput_cny_per_mwh)
    record = execution.input_record
    if record is None or record.snapshot_scope != "reference_and_execution":
        return None
    try:
        snapshot = json.loads(record.input_snapshot_json)
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("study"), dict):
            return None
        study = SingleFleetProfile.model_validate(snapshot["study"])
    except (json.JSONDecodeError, ValidationError):
        return None
    if study.periods * study.step_minutes != execution.total_minutes:
        return None
    return optimized_execution_bill(execution, study.purchase_price, study.step_minutes, study.storage_throughput_cny_per_mwh)


def archived_single_result(
    record: FrozenHourRun,
    study: HourStudyInput,
    result: HourStudyResult,
    recorded_at: str,
) -> dict:
    """Project recorded interval quantities and leave minute evidence absent."""
    request = record.request
    network = resolve_hour_network(study.network)
    interval_hours = study.step_minutes / 60
    initial_hour = study.start.hour + study.start.minute / 60
    points = []
    for i, after in enumerate(result.dispatched_flow):
        magnitude = hypot(after.pcc_p_mw, after.pcc_q_mvar)
        points.append(
            dict(
                time_hour=(initial_hour + i * interval_hours) % 24,
                price_cny_per_mwh=study.purchase_price[i],
                load_mw=sum(study.p_load_mw[i]),
                load_mvar=sum(study.q_load_mvar[i]),
                p_grid_optimized_mw=after.pcc_p_mw,
                q_grid_optimized_mvar=after.pcc_q_mvar,
                power_factor=after.pcc_p_mw / magnitude if magnitude else 1.0,
                wind_available_mw=sum(d.available_mw[i] for d in study.wind),
                wind_used_mw=result.wind_mw[i],
                pv_available_mw=sum(d.available_mw[i] for d in study.pv),
                pv_used_mw=result.pv_mw[i],
                wind_q_mvar=0,
                svg_q_mvar=0,
                storage_charge_mw=sum(d.charge_mw[i] for d in result.storage),
                storage_discharge_mw=sum(d.discharge_mw[i] for d in result.storage),
                storage_energy_mwh=sum(d.end_mwh[i] for d in result.storage),
                minimum_voltage_pu=min(after.voltage_pu.values()),
                maximum_voltage_pu=max(after.voltage_pu.values()),
                maximum_line_loading_pu=max(after.loading_pu.values(), default=0),
                active_loss_mw=after.loss_mw,
                p_grid_security_floor_mw=0,
                p_grid_security_headroom_mw=after.pcc_p_mw,
            )
        )
    pending = "历史记录保存了分时段计划与潮流，分钟闭环未记录。"
    return dict(
        metadata=dict(
            generated_at=recorded_at,
            scenario_type=request["scenario_type"],
            region=request["region"],
            steps=study.periods,
            dt_hours=interval_hours,
            formulation=request["solver"]["formulation"],
            dataset_sha256=record.study_input_sha256,
            profile_kind="archived_interval_dispatch",
        ),
        request=request,
        single_execution=SingleExecution(
            version="single-execution-v9",
            region=request["region"],
            status="not_computed",
            reason=pending,
            storage_enabled=request["storage_enabled"],
            policy=ExecutionPolicy(
                second_inputs=SecondInputPolicy(
                    step_seconds=request["sample_step_seconds"]
                )
            ),
            total_minutes=study.periods * study.step_minutes,
            profile_assumptions=study.assumptions,
            input_record=SingleInputRecord(
                recorded_at=recorded_at,
                code_snapshot_phase="before_run",
                code_sha256=record.code_sha256,
                snapshot_scope="reference_only",
                input_sha256=record.study_input_sha256,
                input_snapshot_json=record.study_json,
                dataset_sha256=record.study_input_sha256,
                runtime_versions=record.runtime_versions,
            ),
        ),
        executive_summary=dict(
            overall_passed=False,
            headline=pending,
            optimized_economic_cost_cny=result.ac_validated_cost_cny,
            optimized_peak_import_mw=max(p["p_grid_optimized_mw"] for p in points),
            total_active_loss_mwh=sum(p["active_loss_mw"] for p in points)
            * interval_hours,
            minimum_power_factor=min(p["power_factor"] for p in points),
            minimum_voltage_pu=min(p["minimum_voltage_pu"] for p in points),
            maximum_voltage_pu=max(p["maximum_voltage_pu"] for p in points),
        ),
        topology_nodes=[
            dict(
                id=b.bus_id,
                label=b.name,
                kind="pcc" if b.bus_id == network.pcc_bus_id else "main",
                region=request["region"],
            )
            for b in network.buses
        ],
        topology_edges=[
            dict(
                id=b.branch_id,
                source=b.parent,
                target=b.child,
                resistance_pu=b.r_pu,
                reactance_pu=b.x_pu,
                capacity_mva=b.s_max_mva,
                tap_ratio=b.tap_ratio,
                branch_kind="transformer" if b.kind.value == "transformer" else "line",
                region=request["region"],
            )
            for b in network.branches
        ],
        validation_items=[
            dict(
                code="AC_NETWORK",
                label="历史调度及潮流复核",
                passed=result.passed,
                scope=request["region"],
                explanation="按原保存的小时调度与潮流结果展示。",
                validation_basis="centralized_reference",
                assessment_status="passed" if result.passed else "violated",
            ),
            dict(
                code="SINGLE_UNIFIED_EXECUTION",
                label="单微网分钟闭环",
                passed=False,
                scope=request["region"],
                explanation=pending,
                validation_basis="minute",
                assessment_status="not_computed",
            ),
        ],
        timeseries=points,
        comparison={
            "optimized_economic_cost_cny": result.ac_validated_cost_cny,
        },
        solver={
            "success": result.passed,
            "status": result.solver_status,
            "mip_gap": result.relative_gap,
        },
    )
