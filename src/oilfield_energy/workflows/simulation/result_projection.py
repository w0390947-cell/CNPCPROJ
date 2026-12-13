"""Project the recorded planning results to the simulation response."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Literal, SupportsFloat, cast

from oilfield_energy.modules.dispatch.contracts import ADMMIteration, OptimizationResult
from oilfield_energy.modules.grid.api import validate_legacy_network_alignment
from oilfield_energy.modules.studies.contracts import (
    ClusterTimeSeriesPoint,
    CommunicationMetrics,
    RegionId,
)
from oilfield_energy.workflows.cluster_execution.contracts_coordination import ADMMResult

from .contracts_result import (
    ADMMHistoryPoint,
    CommunicationSummary,
    TimeSeriesPoint,
    TopologyEdge,
    TopologyNode,
    ValidationItem,
)

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from .contracts_numerical import MicrogridData, ProjectCase


def _trajectory_point(values: Mapping[str, object], field: str, index: int) -> float:
    return float(cast(Sequence[SupportsFloat], values[field])[index])


def _sum_bus_profiles(profiles: Iterable[NDArray[np.generic]]) -> NDArray[np.float64]:
    import numpy as np

    values = cast("list[NDArray[np.float64]]", list(profiles))
    return np.sum(np.vstack(values), axis=0)


def _node_kind(bus: str, microgrid: MicrogridData) -> Literal["pcc", "main", "wind", "pv", "flex"]:
    if bus == microgrid.pcc_bus:
        return "pcc"
    if bus in microgrid.wind_capacity_mw:
        return "wind"
    if bus in microgrid.pv_capacity_mw:
        return "pv"
    if bus in {microgrid.storage.bus, microgrid.svg_bus}:
        return "flex"
    return "main"


def regional_topology(
    microgrid: MicrogridData, *, region: RegionId | None = None
) -> tuple[list[TopologyNode], list[TopologyEdge]]:
    lines = validate_legacy_network_alignment(microgrid).branches
    nodes = [
        TopologyNode(
            id=bus,
            label=bus.rsplit("_", 1)[-1],
            kind=_node_kind(bus, microgrid),
            region=region,
        )
        for bus in microgrid.buses
    ]
    edges = [
        TopologyEdge(
            id=line.name,
            source=line.parent,
            target=line.child,
            resistance_pu=line.r_pu,
            reactance_pu=line.x_pu,
            capacity_mva=line.s_max_mva,
            branch_kind=line.kind.value,
            tap_ratio=line.tap_ratio,
            region=region,
        )
        for line in lines
    ]
    return nodes, edges


def planning_validation_items(
    region: str,
    validation: Mapping[str, object],
    ac_validation: Mapping[str, object],
    pf_min: float,
) -> list[ValidationItem]:
    local = cast(Mapping[str, Mapping[str, object]], validation["microgrids"])[region]
    ac_local = cast(Mapping[str, Mapping[str, object]], ac_validation["microgrids"])[region]
    specifications = [
        ("NO_REVERSE_FLOW", "PCC 防倒送", "no_reverse", "PCC 受电功率满足防倒送约束"),
        (
            "PLANNING_SECURITY",
            "计划安全下界",
            "planning_security_floor_compliant",
            "PCC 计划满足时变安全下界",
        ),
        ("POWER_FACTOR", "功率因数", "pf_compliant", f"{region} 区域 PCC 功率因数下限为 {pf_min}"),
        ("VOLTAGE", "节点电压", "voltage_compliant", "所有节点电压处于允许范围"),
        ("LINE_CAPACITY", "线路容量", "line_capacity_compliant", "所有线路负载率不超过容量"),
        ("STORAGE_MODE", "储能充放电互斥", "storage_not_simultaneous", "储能未同时充电和放电"),
        ("STORAGE_ENERGY", "储能能量边界", "storage_energy_compliant", "储能能量处于允许范围"),
    ]
    items = [
        ValidationItem(
            code=code,
            label=label,
            passed=bool(local[key]),
            actual=bool(local[key]),
            limit=True,
            scope=region,
            explanation=explanation,
        )
        for code, label, key, explanation in specifications
    ]
    items.append(
        ValidationItem(
            code="INDEPENDENT_AC",
            label="独立 AC 潮流复核",
            passed=bool(ac_local["passed"]),
            actual=bool(ac_local["passed"]),
            limit=True,
            scope=region,
            explanation="独立 AC 潮流收敛且电压、线路、功率因数和倒送复核通过",
        )
    )
    return items


def regional_plan_points(
    case: ProjectCase,
    microgrid: MicrogridData,
    optimized: OptimizationResult,
) -> list[TimeSeriesPoint]:
    import numpy as np
    from numpy.typing import ArrayLike

    opt = optimized.microgrids[microgrid.name]
    voltage = np.asarray(cast(ArrayLike, opt["voltage_pu"]), dtype=float)
    loading = np.asarray(cast(ArrayLike, opt["line_loading_pu"]), dtype=float)
    load_p = _sum_bus_profiles(microgrid.load_p_mw.values())
    load_q = _sum_bus_profiles(microgrid.load_q_mvar.values())
    energy = np.asarray(cast(ArrayLike, opt["storage_energy_mwh"]), dtype=float)
    floor = np.asarray(cast(ArrayLike, opt["p_grid_security_floor_mw"]), dtype=float)
    headroom = np.asarray(cast(ArrayLike, opt["p_grid_security_headroom_mw"]), dtype=float)

    points: list[TimeSeriesPoint] = []
    for index, hour in enumerate(case.time_hours):
        line_loading = loading[:, index]
        points.append(
            TimeSeriesPoint(
                time_hour=float(hour),
                price_cny_per_mwh=float(case.price_cny_per_mwh[index]),
                load_mw=float(load_p[index]),
                load_mvar=float(load_q[index]),
                p_grid_optimized_mw=_trajectory_point(opt, "p_grid_mw", index),
                q_grid_optimized_mvar=_trajectory_point(opt, "q_grid_mvar", index),
                power_factor=_trajectory_point(opt, "power_factor", index),
                wind_available_mw=_trajectory_point(opt, "wind_available_mw", index),
                wind_used_mw=_trajectory_point(opt, "wind_used_mw", index),
                wind_q_mvar=_trajectory_point(opt, "wind_q_mvar", index),
                pv_available_mw=_trajectory_point(opt, "pv_available_mw", index),
                pv_used_mw=_trajectory_point(opt, "pv_used_mw", index),
                storage_charge_mw=_trajectory_point(opt, "storage_charge_mw", index),
                storage_discharge_mw=_trajectory_point(opt, "storage_discharge_mw", index),
                storage_energy_mwh=float(energy[index + 1]),
                svg_q_mvar=_trajectory_point(opt, "svg_q_mvar", index),
                minimum_voltage_pu=float(np.min(voltage[:, index])),
                maximum_voltage_pu=float(np.max(voltage[:, index])),
                maximum_line_loading_pu=float(np.max(line_loading)) if line_loading.size else 0.0,
                active_loss_mw=_trajectory_point(opt, "loss_mw", index),
                p_grid_security_floor_mw=float(floor[index]),
                p_grid_security_headroom_mw=float(headroom[index]),
            )
        )
    return points


def combined_topology(
    case: ProjectCase, names: list[str]
) -> tuple[list[TopologyNode], list[TopologyEdge]]:
    lookup = {microgrid.name: microgrid for microgrid in case.microgrids}
    nodes: list[TopologyNode] = []
    edges: list[TopologyEdge] = []
    for name in names:
        local_nodes, local_edges = regional_topology(lookup[name], region=name)
        # Regional object IDs are local to their original single-grid version.
        if case.dataset_revision == "research-cluster-v1":
            local_nodes = [
                n.model_copy(update={"id": f"{name}::{n.id}", "label": f"{name} · {n.label}"})
                for n in local_nodes
            ]
            local_edges = [
                e.model_copy(
                    update={
                        "id": f"{name}::{e.id}",
                        "source": f"{name}::{e.source}",
                        "target": f"{name}::{e.target}",
                    }
                )
                for e in local_edges
            ]
        nodes.extend(local_nodes)
        edges.extend(local_edges)
    return nodes, edges


def cluster_plan_points(
    case: ProjectCase,
    names: list[str],
    aggregate_renewable: NDArray[np.float64],
    aggregate_import_mw: NDArray[np.float64],
    aggregate_q_mvar: NDArray[np.float64],
    regional_import_mw: dict[str, NDArray[np.float64]],
) -> list[ClusterTimeSeriesPoint]:
    import numpy as np

    lookup = {microgrid.name: microgrid for microgrid in case.microgrids}
    aggregate_load = np.sum(
        np.vstack([_sum_bus_profiles(lookup[name].load_p_mw.values()) for name in names]), axis=0
    )
    return [
        ClusterTimeSeriesPoint(
            time_hour=float(hour),
            aggregate_load_mw=float(aggregate_load[index]),
            aggregate_renewable_mw=float(aggregate_renewable[index]),
            aggregate_import_mw=float(aggregate_import_mw[index]),
            aggregate_q_mvar=float(aggregate_q_mvar[index]),
            import_limit_mw=float(case.cluster_import_limit_mw),
            regional_import_mw={name: float(regional_import_mw[name][index]) for name in names},
        )
        for index, hour in enumerate(case.time_hours)
    ]


def admm_history(history: ADMMResult | Iterable[ADMMIteration]) -> list[ADMMHistoryPoint]:
    """Project legacy complete results and explicit iteration streams."""
    iterations = history.history if isinstance(history, ADMMResult) else history
    return [
        ADMMHistoryPoint(
            iteration=item.iteration,
            primal_residual=item.primal_residual,
            dual_residual=item.dual_residual,
            primal_tolerance=item.primal_tolerance,
            dual_tolerance=item.dual_tolerance,
            fresh_region_count=item.fresh_region_count,
            convergence_streak=item.convergence_streak,
            fallback_regions=list(item.fallback_regions),
            coordination=item.coordination,
        )
        for item in iterations
    ]


def communication_summary(metrics: CommunicationMetrics) -> CommunicationSummary:
    return CommunicationSummary(
        sent=metrics.sent,
        delivered=metrics.delivered,
        dropped=0,
        delayed=0,
        outage_dropped=0,
        stale_uses=metrics.stale_uses,
        fallback_uses=metrics.fallback_uses,
        loss_probability=0.0,
    )
