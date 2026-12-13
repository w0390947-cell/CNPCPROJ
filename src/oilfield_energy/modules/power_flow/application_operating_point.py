"""Evaluate fixed-injection AC flow and operating limits on a resolved grid."""

from __future__ import annotations

from math import hypot, sqrt

import numpy as np

from oilfield_energy.modules.grid.contracts import ResolvedNetwork

from .application_numerics import validate_bus_demands
from .application_radial_sweep import backward_forward_sweep_resolved
from .contracts_operating_point import (
    BranchFlowResult,
    BusFlowResult,
    NetworkOperatingPoint,
    NetworkSecurityLimits,
    PointFlowResult,
    ScenarioStatus,
    SecurityViolation,
)


def operating_point_input_reasons(
    point: NetworkOperatingPoint, bus_ids: tuple[str, ...]
) -> tuple[str, ...]:
    return validate_bus_demands(
        bus_ids,
        point.p_demand_mw_by_bus,
        point.q_demand_mvar_by_bus,
        quality_valid=point.quality_valid,
        coherent=point.coherent,
    )


def evaluate_operating_point(
    network: ResolvedNetwork,
    point: NetworkOperatingPoint,
    limits: NetworkSecurityLimits,
    *,
    slack_voltage_pu: float = 1.0,
) -> PointFlowResult:
    """固定净注入AC校核；保留越限，缺少电压基准时工程单位量返回None。"""
    bus_ids = tuple(bus.bus_id for bus in network.buses)
    reasons = operating_point_input_reasons(point, bus_ids)
    if reasons:
        return PointFlowResult(point.point_id, point.source, ScenarioStatus.INVALID_INPUT, reasons)
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        try:
            flow = backward_forward_sweep_resolved(
                network,
                np.asarray([point.p_demand_mw_by_bus[b] for b in bus_ids]),
                np.asarray([point.q_demand_mvar_by_bus[b] for b in bus_ids]),
                slack_voltage_pu=slack_voltage_pu,
                tolerance=limits.flow_tolerance,
                max_iterations=limits.max_iterations,
                power_tolerance_pu=limits.power_tolerance_pu,
                singular_voltage_pu=limits.singular_voltage_pu,
            )
        except (FloatingPointError, OverflowError):
            return PointFlowResult(
                point.point_id, point.source, ScenarioStatus.NOT_CONVERGED, ("NUMERIC_FAILURE",)
            )
    if not flow["converged"]:
        return PointFlowResult(
            point.point_id,
            point.source,
            ScenarioStatus.NOT_CONVERGED,
            ("AC_NOT_CONVERGED", str(flow.get("stop_reason", "UNKNOWN"))),
            iterations=flow["iterations"],
            maximum_power_balance_residual_pu=flow.get("maximum_power_balance_residual_pu"),
        )
    bus_results: list[BusFlowResult] = []
    for index, bus in enumerate(network.buses):
        voltage_pu = float(flow["voltage_pu"][index])
        nominal_voltage_kv = bus.nominal_voltage_kv
        bus_results.append(
            BusFlowResult(
                bus.bus_id,
                voltage_pu,
                float(flow["fixed_shunt_q_mvar_by_bus"][bus.bus_id]),
                voltage_pu * nominal_voltage_kv if nominal_voltage_kv is not None else None,
            )
        )
    buses = tuple(bus_results)
    voltage_kv = {bus.bus_id: bus.voltage_kv for bus in buses}

    def terminal_current(p: float, q: float, bus: str) -> float | None:
        voltage = voltage_kv[bus]
        return (
            1000 * hypot(p, q) / (sqrt(3) * voltage)
            if voltage is not None and voltage > 0
            else None
        )

    branches = tuple(
        BranchFlowResult(
            line.branch_id,
            line.parent,
            line.child,
            line.tap_ratio,
            float(flow["line_sending_p_mw"][i]),
            float(flow["line_sending_q_mvar"][i]),
            float(flow["line_receiving_p_mw"][i]),
            float(flow["line_receiving_q_mvar"][i]),
            float(flow["line_loading_pu"][i]),
            float(flow["line_p_loss_mw"][i]),
            float(flow["line_q_loss_mvar"][i]),
            line.kind.value,
            terminal_current(
                float(flow["line_sending_p_mw"][i]),
                float(flow["line_sending_q_mvar"][i]),
                line.parent,
            ),
            terminal_current(
                float(flow["line_receiving_p_mw"][i]),
                float(flow["line_receiving_q_mvar"][i]),
                line.child,
            ),
        )
        for i, line in enumerate(network.branches)
    )
    p, q = float(flow["pcc_p_mw"]), float(flow["pcc_q_mvar"])
    pf = abs(p) / hypot(p, q) if hypot(p, q) > 1e-12 else 1.0
    violations: list[SecurityViolation] = []
    eps = limits.comparison_tolerance
    for bus in buses:
        if bus.voltage_pu < limits.voltage_min_pu - eps:
            violations.append(
                SecurityViolation("VOLTAGE_LOW", bus.bus_id, bus.voltage_pu, limits.voltage_min_pu)
            )
        if bus.voltage_pu > limits.voltage_max_pu + eps:
            violations.append(
                SecurityViolation("VOLTAGE_HIGH", bus.bus_id, bus.voltage_pu, limits.voltage_max_pu)
            )
    for branch in branches:
        if branch.loading_pu > 1.0 + eps:
            violations.append(
                SecurityViolation("BRANCH_OVERLOAD", branch.branch_id, branch.loading_pu, 1.0)
            )
    for condition, code, actual, limit in (
        (p < limits.pcc_import_min_mw - eps, "PCC_IMPORT_LOW", p, limits.pcc_import_min_mw),
        (p > limits.pcc_import_max_mw + eps, "PCC_IMPORT_HIGH", p, limits.pcc_import_max_mw),
        (pf < limits.power_factor_min - eps, "PCC_POWER_FACTOR_LOW", pf, limits.power_factor_min),
    ):
        if condition:
            violations.append(SecurityViolation(code, network.pcc_bus_id, actual, limit))
    return PointFlowResult(
        point.point_id,
        point.source,
        ScenarioStatus.VIOLATION if violations else ScenarioStatus.SECURE,
        iterations=flow["iterations"],
        pcc_import_mw=p,
        pcc_reactive_mvar=q,
        power_factor=pf,
        loss_mw=float(flow["loss_mw"]),
        reactive_loss_mvar=float(flow["reactive_loss_mvar"]),
        buses=buses,
        branches=branches,
        violations=tuple(violations),
        maximum_power_balance_residual_pu=flow["maximum_power_balance_residual_pu"],
    )
