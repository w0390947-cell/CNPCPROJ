"""Solve the balanced constant-power equations on a resolved radial grid."""

from __future__ import annotations

import numpy as np
from numpy.typing import ArrayLike

from oilfield_energy.modules.grid.contracts import NetworkPhaseModel, ResolvedNetwork

from .application_numerics import assess_power_balance, constant_power_current
from .contracts import (
    FlowNumerics,
    RadialBalanceBranch,
    RadialSweepResult,
    SingularPowerVoltage,
)


def backward_forward_sweep_resolved(
    network: ResolvedNetwork,
    p_demand_mw: ArrayLike,
    q_demand_mvar: ArrayLike,
    *,
    slack_voltage_pu: float = 1.0,
    tolerance: float = 1e-10,
    max_iterations: int = 100,
    power_tolerance_pu: float = 1e-8,
    singular_voltage_pu: float = 1e-8,
) -> RadialSweepResult:
    """计算已解析径向网络；输入按 network.buses 排序且不含固定并联补偿。

    该入口不依赖单储能/单SVG的旧 MicrogridData，可用于纯网络场景。
    """
    if isinstance(slack_voltage_pu, (bool, str)) or not np.isfinite(slack_voltage_pu) or slack_voltage_pu <= 0:
        raise ValueError("slack_voltage_pu must be a finite positive voltage magnitude")
    numerics = FlowNumerics(tolerance, power_tolerance_pu, singular_voltage_pu)
    if type(max_iterations) is not int or max_iterations < 1:
        raise ValueError("max_iterations must be a positive integer")
    buses = tuple(bus.bus_id for bus in network.buses)
    lines = network.branches
    n_bus = len(buses)
    p = np.asarray(p_demand_mw, dtype=float)
    q = np.asarray(q_demand_mvar, dtype=float)
    if p.shape != (n_bus,) or q.shape != (n_bus,):
        raise ValueError("P/Q demand must contain one value for every network bus")
    if not np.all(np.isfinite(p)) or not np.all(np.isfinite(q)):
        raise ValueError("P/Q demand must be finite")
    if network.phase_model is not NetworkPhaseModel.BALANCED_POSITIVE_SEQUENCE:
        raise ValueError("only balanced positive-sequence networks are supported")
    visited = {network.pcc_bus_id}
    if network.pcc_bus_id not in buses or len(set(buses)) != n_bus:
        raise ValueError("invalid resolved bus/PCC identity")
    for line in lines:
        if line.parent not in visited or line.child in visited or line.child not in buses:
            raise ValueError("resolved branches must be a topologically ordered rooted tree")
        if not np.isclose(line.phase_shift_degrees, 0.0, rtol=0.0, atol=1e-12):
            raise ValueError("phase-shifting transformers are not supported")
        visited.add(line.child)
    if visited != set(buses):
        raise ValueError("resolved network is disconnected")
    bus_index = {bus: idx for idx, bus in enumerate(buses)}
    slack = bus_index[network.pcc_bus_id]
    base_mva = network.base_mva
    shunt_q_nominal = np.asarray(
        [network.shunt_q_nominal_mvar_by_bus[bus] for bus in buses],
        dtype=float,
    )
    # p/q_demand 只含负荷与可控设备的净恒功率需求。固定并联补偿属于
    # 网络台账，按恒导纳模型 Q=Q_nominal*|V|² 单独形成电流。
    s_pu = (p + 1j * q) / base_mva
    voltage = np.full(n_bus, complex(slack_voltage_pu), dtype=complex)
    branch_current = np.zeros(len(lines), dtype=complex)
    converged = False
    stop_reason = "MAX_ITERATIONS"
    power_residual_pu = None
    accumulated = np.zeros(n_bus, dtype=complex)
    balance_branches = tuple(
        RadialBalanceBranch(
            bus_index[line.parent],
            bus_index[line.child],
            complex(line.r_pu, line.x_pu),
            line.tap_ratio,
        )
        for line in lines
    )

    iteration = 0
    for iteration in range(1, max_iterations + 1):
        old_voltage = voltage.copy()
        try:
            bus_current = constant_power_current(s_pu, voltage, numerics.singular_voltage_pu)
        except SingularPowerVoltage:
            stop_reason = "SINGULAR_CONSTANT_POWER_VOLTAGE"
            break
        bus_current += 1j * (shunt_q_nominal / base_mva) * voltage
        accumulated = bus_current.copy()
        for line_idx in range(len(lines) - 1, -1, -1):
            line = lines[line_idx]
            child = bus_index[line.child]
            parent = bus_index[line.parent]
            branch_current[line_idx] = accumulated[child]
            tap = line.tap_ratio * np.exp(1j * np.deg2rad(line.phase_shift_degrees))
            accumulated[parent] += branch_current[line_idx] / np.conj(tap)

        voltage[slack] = complex(slack_voltage_pu)
        for line_idx, line in enumerate(lines):
            parent = bus_index[line.parent]
            child = bus_index[line.child]
            z = line.r_pu + 1j * line.x_pu
            tap = line.tap_ratio * np.exp(1j * np.deg2rad(line.phase_shift_degrees))
            voltage[child] = voltage[parent] / tap - z * branch_current[line_idx]
        if float(np.max(np.abs(voltage - old_voltage))) <= tolerance:
            # Small changes alone cannot establish a constant-power solution.
            try:
                constant_power_current(s_pu, voltage, numerics.singular_voltage_pu)
                residual = assess_power_balance(
                    voltage,
                    s_pu,
                    shunt_q_nominal / base_mva,
                    balance_branches,
                    slack,
                )
            except SingularPowerVoltage:
                stop_reason = "SINGULAR_CONSTANT_POWER_VOLTAGE"
                break
            power_residual_pu = residual.maximum_pu
            if power_residual_pu <= numerics.power_balance_tolerance_pu:
                converged = True
                stop_reason = "CONVERGED"
                break
            stop_reason = "POWER_BALANCE_RESIDUAL"

    root_current = accumulated[slack]
    pcc_power_mva = voltage[slack] * np.conj(root_current) * base_mva
    loss_mw = float(sum(
        line.r_pu * abs(branch_current[idx]) ** 2 * base_mva
        for idx, line in enumerate(lines)
    ))
    reactive_loss_mvar = float(sum(
        line.x_pu * abs(branch_current[idx]) ** 2 * base_mva
        for idx, line in enumerate(lines)
    ))
    loading = np.zeros(len(lines))
    sending_p = np.zeros(len(lines))
    sending_q = np.zeros(len(lines))
    receiving_p = np.zeros(len(lines))
    receiving_q = np.zeros(len(lines))
    current_squared_mva2 = np.zeros(len(lines))
    p_loss_line = np.zeros(len(lines))
    q_loss_line = np.zeros(len(lines))
    for idx, line in enumerate(lines):
        tap = line.tap_ratio * np.exp(1j * np.deg2rad(line.phase_shift_degrees))
        sending_voltage = voltage[bus_index[line.parent]] / tap
        sending_power = sending_voltage * np.conj(branch_current[idx]) * base_mva
        receiving_power = voltage[bus_index[line.child]] * np.conj(branch_current[idx]) * base_mva
        sending_p[idx] = float(np.real(sending_power))
        sending_q[idx] = float(np.imag(sending_power))
        receiving_p[idx] = float(np.real(receiving_power))
        receiving_q[idx] = float(np.imag(receiving_power))
        current_squared_mva2[idx] = abs(branch_current[idx]) ** 2 * base_mva ** 2
        p_loss_line[idx] = line.r_pu * current_squared_mva2[idx] / base_mva
        q_loss_line[idx] = line.x_pu * current_squared_mva2[idx] / base_mva
        loading[idx] = max(abs(sending_power), abs(receiving_power)) / line.s_max_mva
    return {
        "converged": converged,
        "physical_values_valid": converged,
        "stop_reason": stop_reason,
        "maximum_power_balance_residual_pu": power_residual_pu,
        "power_tolerance_pu": numerics.power_balance_tolerance_pu,
        "singular_voltage_pu": numerics.singular_voltage_pu,
        "voltage_step_tolerance_pu": numerics.voltage_step_tolerance_pu,
        "iterations": iteration,
        "slack_voltage_pu": float(slack_voltage_pu),
        "voltage_pu": np.abs(voltage),
        "pcc_p_mw": float(np.real(pcc_power_mva)),
        "pcc_q_mvar": float(np.imag(pcc_power_mva)),
        "loss_mw": loss_mw,
        "reactive_loss_mvar": reactive_loss_mvar,
        "line_sending_p_mw": sending_p,
        "line_sending_q_mvar": sending_q,
        "line_receiving_p_mw": receiving_p,
        "line_receiving_q_mvar": receiving_q,
        "line_current_squared_mva2": current_squared_mva2,
        "line_p_loss_mw": p_loss_line,
        "line_q_loss_mvar": q_loss_line,
        "line_loading_pu": loading,
        "line_ids": tuple(line.branch_id for line in lines),
        "line_parent_bus_ids": tuple(line.parent for line in lines),
        "line_child_bus_ids": tuple(line.child for line in lines),
        "line_tap_ratios": np.asarray([line.tap_ratio for line in lines]),
        "network_operating_mode_id": network.operating_mode_id,
        "network_contingency_id": network.contingency_id,
        "fixed_shunt_q_nominal_mvar_by_bus": dict(network.shunt_q_nominal_mvar_by_bus),
        "fixed_shunt_q_mvar_by_bus": {
            bus: network.shunt_q_nominal_mvar_by_bus[bus] * abs(voltage[bus_index[bus]]) ** 2
            for bus in buses
        },
    }
