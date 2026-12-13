"""Compose development CLI studies and persist their original report formats."""

from dataclasses import asdict, replace
from pathlib import Path
from typing import cast

import numpy as np
from numpy.typing import NDArray

from ...modules.dispatch.contracts import OptimizationResult
from ...modules.grid.contracts import NetworkContingency
from ...modules.power_flow.contracts import NetworkOperatingPoint, NetworkSecurityLimits
from ...workflows.simulation.api import validate_ac_dispatch, validate_dispatch_result
from ...workflows.simulation.contracts import ScenarioType, SimulationRequest, SolverOptions
from ...workflows.study_execution.api import build_network_scenarios, evaluate_network_scenarios
from .cluster_study import ClusterBatchLimits, run_cluster_study
from .dispatch_reports import (
    plot_cluster,
    plot_microgrid,
    write_case_data,
    write_legacy_single_timeseries,
    write_summary,
    write_timeseries_csv,
)
from .field_audit_report import write_field_data_audit
from .network_scenario_archive import write_network_scenario_outputs
from .project_dataset import build_synthetic_case


def _require_success(label: str, result: OptimizationResult) -> None:
    if not result.success:
        raise RuntimeError(f"{label} failed: status={result.status}, message={result.message}")


def run(steps: int, output: Path, time_limit: float) -> None:
    from .reference_scip import solve_case_ac_consistent
    from .simulation import run_simulation

    if not 1 <= steps <= 96:
        raise ValueError("run needs 1 to 96 quarter-hour single-grid intervals")
    output.mkdir(parents=True, exist_ok=True)
    print("Solving the single-microgrid case...")
    single = run_simulation(SimulationRequest(steps=steps))
    single_execution = single.single_execution
    write_summary(output / "single_result.json", single.model_dump(mode="json"))
    if single.timeseries:
        write_legacy_single_timeseries(
            output / "single_timeseries.csv", single.timeseries, single.metadata.region
        )
        plot_microgrid(
            output / "single_dispatch.png",
            [point.model_dump() for point in single.timeseries],
            single.metadata.region,
        )
    case = build_synthetic_case(steps=steps)
    cluster_names = [mg.name for mg in case.microgrids]
    exactness: dict[str, object] = {}

    def solve_dispatch(label: str, *, storage_enabled: bool) -> OptimizationResult:
        checked = solve_case_ac_consistent(
            case,
            cluster_names,
            storage_enabled=storage_enabled,
            cluster_coordination=True,
            time_limit_seconds=time_limit,
            feasibility_start=True,
        )
        exactness[label] = {
            "passed": checked.passed,
            "stop_reason": checked.stop_reason,
            "iterations": checked.iterations,
            "history": [asdict(item) for item in checked.history],
        }
        if not checked.passed:
            raise RuntimeError(f"{label} failed AC consistency: {checked.stop_reason}")
        return checked.optimization

    print("Solving three-microgrid coordinated case...")
    cluster_optimized = solve_dispatch("cluster_optimized", storage_enabled=True)
    _require_success("cluster optimized", cluster_optimized)

    cluster_metrics = {
        "optimized_economic_cost_cny": float(
            cast(float, cluster_optimized.cluster["economic_cost_cny"])
        ),
        "optimized_peak_import_mw": float(cast(float, cluster_optimized.cluster["peak_import_mw"])),
    }
    cluster_result = (
        None
        if steps < 4
        else run_cluster_study(
            SimulationRequest(
                name="Cluster rolling study",
                scenario_type=ScenarioType.CLUSTER_COORDINATION,
                steps=steps,
                solver=SolverOptions(time_limit_seconds=time_limit),
            ),
            output / "cluster_rolling",
        )
    )
    payload = {
        "case_notice": "全部网络与运行数据均为参数化模拟数据，不代表长庆油田真实数据。",
        "network_formulation": "AC-consistent Branch Flow MISOCP",
        "ac_consistency": exactness,
        "steps": steps,
        "dt_hours": case.assumptions.dt_hours,
        "single_microgrid": {
            "unified_execution": single_execution.model_dump(mode="json")
            if single_execution
            else None,
            "unified_execution_passed": single_execution.status == "passed"
            if single_execution
            else False,
            "dt_hours": single.metadata.dt_hours,
            "comparison": single.comparison,
            "validation": {
                "passed": single.executive_summary.overall_passed,
                "items": [item.model_dump(mode="json") for item in single.validation_items],
            },
            "solver_message": single.solver.get("status"),
            "mip_gap": single.solver.get("optimized", {}).get("relative_gap"),
            "computation_quality": single.computation_quality.model_dump(mode="json")
            if single.computation_quality
            else None,
        },
        "multi_microgrid": {
            "execution_scope": "cluster-rolling-v1" if cluster_result else "reference_only",
            "cluster_execution": cluster_result.cluster_execution.model_dump(mode="json")
            if cluster_result and cluster_result.cluster_execution
            else None,
            "microgrid_count": len(cluster_names),
            "comparison": cluster_metrics,
            "validation": validate_dispatch_result(case, cluster_optimized, cluster_names),
            "ac_power_flow_validation": validate_ac_dispatch(
                case, cluster_optimized, cluster_names
            ),
            "model_size": cluster_optimized.model_size,
            "solver_message": cluster_optimized.message,
            "mip_gap": cluster_optimized.mip_gap,
        },
    }
    write_summary(output / "summary.json", payload)
    write_case_data(output / "synthetic_case.json", case)
    write_timeseries_csv(output / "cluster_timeseries.csv", case, cluster_optimized, cluster_names)
    plot_cluster(output / "cluster_dispatch.png", case, cluster_optimized, cluster_names)
    print(f"Results written to: {output.resolve()}")
    if cluster_result is not None and (
        cluster_result.cluster_execution is None
        or cluster_result.cluster_execution.status != "passed"
    ):
        raise RuntimeError(
            "cluster rolling execution not certified; inspect saved execution evidence"
        )
    if not single.executive_summary.overall_passed:
        raise RuntimeError("single-microgrid checks did not all pass; inspect single_result.json")


def run_cluster(
    steps: int,
    output: Path,
    time_limit: float,
    *,
    request_file: Path | None = None,
    total_seconds: float = ClusterBatchLimits().total_seconds,
) -> None:
    """Compose the same request/service as the Web entry; save evidence before checking status."""
    request = (
        SimulationRequest.model_validate_json(request_file.read_bytes())
        if request_file is not None
        else SimulationRequest(
            name="Cluster rolling study",
            scenario_type=ScenarioType.CLUSTER_COORDINATION,
            steps=steps,
            solver=SolverOptions(time_limit_seconds=time_limit),
        )
    )
    result = run_cluster_study(request, output, total_seconds=total_seconds)
    execution = result.cluster_execution
    print(f"Results written to: {output.resolve()}")
    if execution is None or execution.status != "passed":
        raise RuntimeError(
            "cluster rolling execution not certified; inspect saved execution evidence"
        )
    print(f"Algorithm: {execution.algorithm_version}; execution: {execution.status}")


def run_hierarchy(
    steps: int,
    output: Path,
    time_limit: float,
    *,
    total_seconds: float = ClusterBatchLimits().total_seconds,
) -> None:
    """Command alias only; the former Python algorithm and result format were retired."""
    print(
        "hierarchical now calls cluster-rolling-v1; exports SimulationResult, not the former hierarchical report."
    )
    run_cluster(steps, output, time_limit, total_seconds=total_seconds)


def run_field_audit(
    output: Path,
    short_circuit_workbook: Path,
    line_load_workbook: Path,
) -> None:
    """只读审计项目方工作簿，输出数据质量和现场算例就绪性报告。"""
    target = output / "field_data_audit.json"
    payload = write_field_data_audit(
        target,
        short_circuit_workbook=short_circuit_workbook,
        line_load_workbook=line_load_workbook,
    )
    print(f"Field-data status: {payload['status']}")
    print(f"Audit written to: {target.resolve()}")


def run_network_scenario_suite(steps: int, output: Path, time_limit: float) -> None:
    from .reference_scip import solve_case_ac_consistent

    """显式合成算例静态N−1演示；完整归档预期的径向孤岛失败。"""
    case = build_synthetic_case(steps=steps)
    names = [mg.name for mg in case.microgrids]
    checked = solve_case_ac_consistent(
        case, names, time_limit_seconds=time_limit, feasibility_start=True
    )
    if not checked.passed:
        raise RuntimeError(f"network scenario base dispatch failed: {checked.stop_reason}")
    summaries: dict[str, object] = {}
    for mg in case.microgrids:
        # 只给标记为 synthetic 的演示算例生成单支路故障；真实台账由甲方定义。
        network = mg.network_model_v2
        if network is None or not network.provenance.synthetic:
            raise ValueError("this command requires an explicit synthetic network")
        network = replace(
            network,
            contingencies=tuple(
                NetworkContingency(
                    f"N-1:{branch.branch_id}",
                    (branch.branch_id,),
                    provenance="synthetic branch outage screening",
                )
                for branch in network.branches
            ),
        )
        dispatch = checked.optimization.microgrids[mg.name]
        active_demand = cast(NDArray[np.float64], dispatch["bus_p_demand_mw"])
        reactive_demand = cast(NDArray[np.float64], dispatch["bus_q_demand_mvar"])
        points = tuple(
            NetworkOperatingPoint(
                point_id=f"t={float(hour):.9g}h",
                source="synthetic AC-consistent optimized net bus demand",
                p_demand_mw_by_bus={
                    bus: float(active_demand[i, t]) for i, bus in enumerate(mg.buses)
                },
                q_demand_mvar_by_bus={
                    bus: float(reactive_demand[i, t]) for i, bus in enumerate(mg.buses)
                },
                quality_valid=True,
                coherent=True,  # 显式合成计划快照，不代表现场质量/时效判定。
            )
            for t, hour in enumerate(case.time_hours)
        )
        batch = evaluate_network_scenarios(
            network,
            points,
            build_network_scenarios(network),
            NetworkSecurityLimits(
                mg.voltage_min_pu,
                mg.voltage_max_pu,
                max(mg.p_grid_min_mw, case.assumptions.no_reverse_margin_mw),
                mg.p_grid_max_mw,
                case.assumptions.pf_min,
            ),
        )
        write_network_scenario_outputs(output / mg.name, batch, model=network, points=points)
        summaries[mg.name] = {
            "scenario_count": len(batch.results),
            "point_count": len(points),
            "all_final_states_secure": batch.all_final_states_secure,
            "n_minus_one_coverage_complete": batch.n_minus_one_coverage_complete,
            "results": {item.scenario.scenario_id: item.status.value for item in batch.results},
        }
        print(
            f"{mg.name}: {len(batch.results)} scenarios; final states secure={batch.all_final_states_secure}"
        )
    write_summary(
        output / "summary.json",
        {
            "scope": "synthetic_fixed_injection_static_network_screening",
            "field_acceptance_certified": False,
            "notice": "径向网络断线导致孤岛是校核发现，不会被标成N−1通过。未定义转供方式不自动补造联络线。",
            "microgrids": summaries,
        },
    )
    print(f"Network scenario reports written to: {output.resolve()}")
