"""Regional branch-flow equations used by nominal and forecast operating points."""

from collections import defaultdict
from collections.abc import Mapping, Sequence

from pyscipopt import Expr, Model, Variable, quicksum

from ..contracts_hourly import (
    IntervalDispatchInput,
    IntervalNetworkReserve,
    IntervalNoSolution,
)
from .interval_conic_start import (
    IntervalConicStart,
    Scalar,
    apparent_limit,
    bind_current_cone,
)

NetworkInjections = defaultdict[str, list[Expr]]


def bind_network(
    model: Model,
    inputs: IntervalDispatchInput,
    reserve: IntervalNetworkReserve,
    start: IntervalConicStart | None = None,
    *,
    measure_losses: bool = False,
) -> tuple[NetworkInjections, NetworkInjections, list[Expr], list[Expr], dict[str, Variable]]:
    base = inputs.base_mva
    p_injection: NetworkInjections = defaultdict(list)
    q_injection: NetworkInjections = defaultdict(list)
    active_losses: list[Expr] = []
    reactive_losses: list[Expr] = []
    voltage = {
        bus: model.addVar(
            lb=1 if bus == inputs.pcc else inputs.min_voltage_pu**2,
            ub=1 if bus == inputs.pcc else inputs.max_voltage_pu**2,
        )
        for bus in inputs.buses
    }
    for i, bus in enumerate(inputs.buses):
        if reserve.voltage_low_pu and reserve.voltage_low_pu[i]:
            model.addCons(voltage[bus] >= (inputs.min_voltage_pu + reserve.voltage_low_pu[i]) ** 2)
        if reserve.voltage_high_pu and reserve.voltage_high_pu[i]:
            maximum = inputs.max_voltage_pu - reserve.voltage_high_pu[i]
            if maximum <= 0:
                raise IntervalNoSolution("empty planning voltage range")
            model.addCons(voltage[bus] <= maximum**2)
    if inputs.shunt_q_mvar:
        for bus, nominal in zip(inputs.buses, inputs.shunt_q_mvar, strict=True):
            if nominal:
                q_injection[bus].append(nominal * voltage[bus])
    for i, line in enumerate(inputs.branches):
        limit = line.s_max_mva / base
        parent_voltage = voltage[line.parent] / line.tap_ratio**2
        p_send = model.addVar(lb=-limit, ub=limit)
        q_send = model.addVar(lb=-limit, ub=limit)
        current = model.addVar(ub=(limit * line.tap_ratio / inputs.min_voltage_pu) ** 2)
        p_receive = p_send - line.r_pu * current
        q_receive = q_send - line.x_pu * current
        if line.minimum_receiving_mw is not None:
            model.addCons(p_receive >= line.minimum_receiving_mw / base)
        if line.minimum_parent_import_mw is not None:
            model.addCons(-p_send >= line.minimum_parent_import_mw / base)
        apparent_limit(model, p_send, q_send, limit, start)
        apparent_limit(model, p_receive, q_receive, limit, start)
        if reserve.branch_mva and reserve.branch_mva[i]:
            reduced = limit - reserve.branch_mva[i] / base
            if reduced < 0:
                raise IntervalNoSolution("empty planning branch capacity range")
            apparent_limit(model, p_send, q_send, reduced, start)
            apparent_limit(model, p_receive, q_receive, reduced, start)
        bind_current_cone(model, p_send, q_send, parent_voltage, current, start)
        model.addCons(
            voltage[line.child]
            == parent_voltage
            - 2 * (line.r_pu * p_send + line.x_pu * q_send)
            + (line.r_pu**2 + line.x_pu**2) * current
        )
        p_injection[line.parent].append(-base * p_send)
        q_injection[line.parent].append(-base * q_send)
        p_injection[line.child].append(base * p_receive)
        q_injection[line.child].append(base * q_receive)
        if measure_losses or inputs.load_margin:
            active_losses.append(base * line.r_pu * current)
        if inputs.load_margin:
            reactive_losses.append(base * line.x_pu * current)
    return p_injection, q_injection, active_losses, reactive_losses, voltage


def bind_load_balance(
    model: Model,
    buses: tuple[str, ...],
    network_p: Mapping[str, Sequence[Scalar]],
    network_q: Mapping[str, Sequence[Scalar]],
    devices_p: Mapping[str, Sequence[Scalar]],
    devices_q: Mapping[str, Sequence[Scalar]],
    p_load: tuple[float, ...],
    q_load: tuple[float, ...],
) -> None:
    for bus, p, q in zip(buses, p_load, q_load, strict=True):
        model.addCons(quicksum((*network_p[bus], *devices_p[bus])) == p)
        model.addCons(quicksum((*network_q[bus], *devices_q[bus])) == q)
