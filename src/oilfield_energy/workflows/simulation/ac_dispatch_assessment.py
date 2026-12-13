"""Recompute AC evidence against the explicit network and an existing dispatch trajectory."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

import numpy as np
from numpy.typing import ArrayLike, NDArray

from oilfield_energy.modules.dispatch.contracts import OptimizationResult
from oilfield_energy.modules.grid.api import validate_legacy_network_alignment
from oilfield_energy.modules.power_flow.api import backward_forward_sweep_resolved
from oilfield_energy.modules.power_flow.contracts import RadialSweepResult

from .contracts_numerical import MicrogridData, ProjectCase


def _series(value: object) -> NDArray[np.float64]:
    # Both dispatch adapters record numeric arrays. Preserve their values and dtype on read.
    return cast(NDArray[np.float64], np.asarray(cast(ArrayLike, value)))


def backward_forward_sweep(
    mg: MicrogridData,
    p_demand_mw: ArrayLike,
    q_demand_mvar: ArrayLike,
    *,
    slack_voltage_pu: float = 1.0,
    tolerance: float = 1e-10,
    max_iterations: int = 100,
    power_tolerance_pu: float = 1e-8,
    singular_voltage_pu: float = 1e-8,
) -> RadialSweepResult:
    """求解一个时刻的径向恒功率潮流。正需求表示负荷，负需求表示发电。"""
    network = validate_legacy_network_alignment(mg)
    return backward_forward_sweep_resolved(
        network,
        p_demand_mw,
        q_demand_mvar,
        slack_voltage_pu=slack_voltage_pu,
        tolerance=tolerance,
        max_iterations=max_iterations,
        power_tolerance_pu=power_tolerance_pu,
        singular_voltage_pu=singular_voltage_pu,
    )


def validate_ac_dispatch(
    case: ProjectCase,
    result: OptimizationResult,
    microgrid_names: Sequence[str],
) -> dict[str, object]:
    lookup = {mg.name: mg for mg in case.microgrids}
    regions: dict[str, dict[str, object]] = {}
    passed = True
    for name in microgrid_names:
        mg = lookup[name]
        network = validate_legacy_network_alignment(mg)
        lines = network.branches
        dispatch = result.microgrids[name]
        p_bus = _series(dispatch["bus_p_demand_mw"])
        q_bus = _series(dispatch["bus_q_demand_mvar"])
        T = p_bus.shape[1]
        voltages = np.zeros((len(mg.buses), T))
        loading = np.zeros((len(lines), T))
        pcc_p = np.zeros(T)
        pcc_q = np.zeros(T)
        losses = np.zeros(T)
        reactive_losses = np.zeros(T)
        line_p_losses = np.zeros((len(lines), T))
        line_q_losses = np.zeros((len(lines), T))
        line_current_squared = np.zeros((len(lines), T))
        converged = np.ones(T, dtype=bool)
        for t in range(T):
            flow = backward_forward_sweep_resolved(network, p_bus[:, t], q_bus[:, t])
            converged[t] = bool(flow["converged"])
            voltages[:, t] = np.asarray(flow["voltage_pu"])
            loading[:, t] = np.asarray(flow["line_loading_pu"])
            pcc_p[t] = float(flow["pcc_p_mw"])
            pcc_q[t] = float(flow["pcc_q_mvar"])
            losses[t] = float(flow["loss_mw"])
            reactive_losses[t] = float(flow["reactive_loss_mvar"])
            line_p_losses[:, t] = np.asarray(flow["line_p_loss_mw"])
            line_q_losses[:, t] = np.asarray(flow["line_q_loss_mvar"])
            line_current_squared[:, t] = np.asarray(flow["line_current_squared_mva2"])
        apparent = np.sqrt(pcc_p**2 + pcc_q**2)
        pf = np.divide(np.abs(pcc_p), apparent, out=np.ones_like(pcc_p), where=apparent > 1e-9)
        security_floor = np.asarray(
            cast(
                ArrayLike,
                dispatch.get(
                    "p_grid_security_floor_mw",
                    np.full(
                        T,
                        max(mg.p_grid_min_mw, case.assumptions.no_reverse_margin_mw),
                    ),
                ),
            ),
            dtype=float,
        )
        if security_floor.shape != (T,):
            raise ValueError(f"{name} dispatch security floor must contain {T} time steps")
        security_headroom = pcc_p - security_floor
        # 网络净注入可行不代表设备计划可行；逐资源独立核对MW额定值和预测上界。
        renewable_violations: list[str] = []
        for kind, available, rated in (
            ("wind", mg.wind_available_mw, mg.wind_capacity_mw),
            ("pv", mg.pv_available_mw, mg.pv_capacity_mw),
        ):
            schedules = dispatch.get(f"{kind}_active_by_bus_mw", {})
            recorded = (
                cast(Mapping[str, ArrayLike], schedules) if isinstance(schedules, Mapping) else None
            )
            if recorded is None or set(recorded) != set(available):
                renewable_violations.append(f"{kind}:missing_or_unexpected_resource")
                continue
            for bus, forecast in available.items():
                values = np.asarray(recorded[bus], dtype=float)
                if values.shape != (T,) or not np.all(np.isfinite(values)):
                    renewable_violations.append(f"{kind}:{bus}:invalid_schedule")
                    continue
                if np.any(values < -1e-6):
                    renewable_violations.append(f"{kind}:{bus}:negative_active_power")
                capacity = rated.get(bus, float("nan"))
                if not np.isfinite(capacity) or capacity < 0 or np.any(values > capacity + 1e-6):
                    renewable_violations.append(f"{kind}:{bus}:rated_capacity_exceeded_or_invalid")
                forecast_values = np.asarray(forecast, dtype=float)
                if (
                    forecast_values.shape != (T,)
                    or not np.all(np.isfinite(forecast_values))
                    or np.any(forecast_values < 0)
                    or np.any(values > forecast_values + 1e-6)
                ):
                    renewable_violations.append(f"{kind}:{bus}:availability_exceeded_or_invalid")
        maximum_loading = float(np.max(loading, initial=0.0))
        local: dict[str, object] = {
            "pcc_p_mw": pcc_p.tolist(),
            "pcc_q_mvar": pcc_q.tolist(),
            "all_converged": bool(np.all(converged)),
            "no_reverse": bool(np.min(pcc_p) >= -1e-6),
            "planning_security_floor_compliant": bool(np.min(security_headroom) >= -1e-6),
            "pf_compliant": bool(np.min(pf) >= case.assumptions.pf_min - 1e-6),
            "voltage_compliant": bool(
                np.min(voltages) >= mg.voltage_min_pu - 1e-6
                and np.max(voltages) <= mg.voltage_max_pu + 1e-6
            ),
            "line_capacity_compliant": maximum_loading <= 1.0 + 1e-6,
            "renewable_active_power_compliant": not renewable_violations,
            "renewable_active_power_violations": renewable_violations,
            "minimum_pcc_import_mw": float(np.min(pcc_p)),
            "minimum_planning_security_floor_mw": float(np.min(security_floor)),
            "maximum_planning_security_floor_mw": float(np.max(security_floor)),
            "minimum_planning_security_headroom_mw": float(np.min(security_headroom)),
            "minimum_power_factor": float(np.min(pf)),
            "minimum_voltage_pu": float(np.min(voltages)),
            "maximum_voltage_pu": float(np.max(voltages)),
            "maximum_line_loading_pu": maximum_loading,
            "total_loss_mwh": float(np.sum(losses) * case.assumptions.dt_hours),
            "total_reactive_loss_mvarh": float(np.sum(reactive_losses) * case.assumptions.dt_hours),
            "maximum_pcc_p_difference_from_linear_mw": float(
                np.max(np.abs(pcc_p - _series(dispatch["p_grid_mw"])))
            ),
            "maximum_pcc_q_difference_from_optimization_mvar": float(
                np.max(np.abs(pcc_q - _series(dispatch["q_grid_mvar"])))
            ),
            "maximum_voltage_difference_from_optimization_pu": float(
                np.max(np.abs(voltages - _series(dispatch["voltage_pu"])))
            ),
        }
        if "line_p_loss_mw" in dispatch:
            local["maximum_line_p_loss_difference_mw"] = float(
                np.max(np.abs(line_p_losses - _series(dispatch["line_p_loss_mw"])), initial=0.0)
            )
            local["maximum_line_q_loss_difference_mvar"] = float(
                np.max(np.abs(line_q_losses - _series(dispatch["line_q_loss_mvar"])), initial=0.0)
            )
            local["maximum_line_current_squared_difference_mva2"] = float(
                np.max(
                    np.abs(line_current_squared - _series(dispatch["line_current_squared_mva2"])),
                    initial=0.0,
                )
            )
        local["passed"] = all(value for value in local.values() if isinstance(value, bool))
        passed = passed and bool(local["passed"])
        regions[name] = local
    return {"microgrids": regions, "passed": passed}
