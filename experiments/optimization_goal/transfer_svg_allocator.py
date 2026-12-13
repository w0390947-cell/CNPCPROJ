"""Allocate SVG motion between electrical components sharing one regional ramp limit."""

from dataclasses import dataclass
from math import acos, isfinite, tan

import numpy as np
from scipy.optimize import linprog, minimize

from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.resources.api import propagate_device_command


@dataclass(frozen=True)
class Movement:
    region: int
    island: int
    device: int
    capacity: float


def allocate(moves, budgets, requests):
    """Maximize the worst fraction of demand met, then the total MVAr response."""
    if any(x < 0 or not isfinite(x) for x in (*budgets, *requests, *(m.capacity for m in moves))):
        raise ValueError("movement budgets must be finite and nonnegative")
    if not moves or not any(requests):
        return ()
    if any(not 0 <= m.region < len(budgets) or not 0 <= m.island < len(requests) for m in moves):
        raise ValueError("foreign device or electrical component")
    if len({(m.region, m.device) for m in moves}) != len(moves):
        raise ValueError("duplicate SVG allocation")
    n = len(moves)
    region_rows = np.zeros((len(budgets), n + 1))
    demand_rows = np.zeros((len(requests), n + 1))
    for i, m in enumerate(moves):
        region_rows[m.region, i] = demand_rows[m.island, i] = 1
    floor = -demand_rows
    floor[:, -1] = requests
    matrix = np.vstack((region_rows, demand_rows, floor))
    rhs = np.array([*budgets, *requests, *([0.] * len(requests))])
    bounds = [(0., m.capacity) for m in moves] + [(0., 1.)]
    result = linprog([0.] * n + [-1.], A_ub=matrix, b_ub=rhs, bounds=bounds, method="highs")
    if not result.success:
        raise ValueError("joint movement allocation failed")
    bounds[-1] = (max(0., result.x[-1] - 1e-9), 1.)
    result = linprog([-1.] * n + [0.], A_ub=matrix, b_ub=rhs, bounds=bounds, method="highs")
    if not result.success or not np.all(np.isfinite(result.x)) or np.any(matrix @ result.x > rhs + 1e-7):
        raise ValueError("invalid regional allocation")
    return tuple(max(0., min(float(value), m.capacity)) for value, m in zip(result.x[:-1], moves, strict=True))


def loss_ordered(members, observations, moves, budgets, values, signs):
    """Preserve each source's assigned response and minimize predicted AC losses."""
    if not values or len(values) == len(observations):
        return values
    by_source = np.zeros((len(observations), len(moves)))
    by_region = np.zeros((len(members), len(moves)))
    centers = []
    for i, m in enumerate(moves):
        by_source[m.island, i] = by_region[m.region, i] = 1.
        r = members[m.region]
        bus = r.network.buses.index(r.devices.resources[m.device].bus)
        centers.append(observations[m.island][0].axes.index((m.region, bus)))
    by_source = by_source[by_source.sum(axis=1) > 0]
    required = by_source @ values

    def predict(x):
        reactive = [list(q) for _, _, q, _ in observations]
        for m, node, move in zip(moves, centers, x, strict=True):
            reactive[m.island][node] -= signs[m.island] * move
        loss = 0.
        margins = []
        for (component, p, _, old), q in zip(observations, reactive, strict=True):
            grid = component.grid
            current = radial_point_observation(grid, p, tuple(q))
            loss += current.pcc_p_mw - sum(p)
            slope = tan(acos(grid.pf_min))
            margins.extend([
                min(current.voltage_pu) - grid.voltage_min_pu, grid.voltage_max_pu - max(current.voltage_pu),
                min(b.rating_mva - max(s, r) for b, s, r in
                    zip(grid.branches, current.sending_mva, current.receiving_mva, strict=True)),
                current.pcc_p_mw - grid.pcc_min_mw, grid.pcc_max_mw - current.pcc_p_mw,
                max(0., abs(old.pcc_q_mvar) - slope * old.pcc_p_mw)
                + slope * current.pcc_p_mw - abs(current.pcc_q_mvar),
            ])
        return loss, min(margins)

    try:
        initial = predict(values)
        solution = minimize(
            lambda x: 1000 * predict(x)[0], values, method="SLSQP",
            constraints=[
                {"type": "eq", "fun": lambda x: by_source @ x - required},
                {"type": "ineq", "fun": lambda x: budgets - by_region @ x},
            ],
            bounds=[(0., m.capacity) for m in moves], options={"maxiter": 25, "ftol": 1e-9},
        )
        x = solution.x
        if (not solution.success or not np.all(np.isfinite(x))
                or np.max(np.abs(by_source @ x - required)) > 1e-8 or np.max(by_region @ x - budgets) > 1e-8
                or any(not 0 <= v <= m.capacity for m, v in zip(moves, x, strict=True))):
            return values
        revised = predict(x)
        if revised[0] + 1e-10 < initial[0] and revised[1] >= 0:
            return tuple(map(float, x))
    except (ArithmeticError, ValueError):
        pass
    return values


def coordinated(members, states, models, base, observations, *, reduce_loss=False):
    budgets = []
    for state, model, cmd in zip(states, models, base, strict=True):
        normal = propagate_device_command(model, state, cmd)
        spent = sum(abs(state.q_mvar[i] - normal.q_mvar[i]) for i, device in enumerate(model.resources)
                    if device.kind != "svg")
        guard = sum(model.settling_resolution for d in model.resources if d.kind == "svg")
        budgets.append(max(0., model.aggregate_q_ramp_mvar - spent - guard))
    moves, selected = [], []
    requests, signs = [], []
    for component, p, q, point in observations:
        grid = component.grid
        if not grid.enforce_power_factor or point.pcc_p_mw <= 0:
            continue
        limit = point.pcc_p_mw * tan(acos(grid.pf_min))
        if abs(point.pcc_q_mvar) <= .5 * limit:
            continue
        sign = 1 if point.pcc_q_mvar > 0 else -1
        for j, region in enumerate(members):
            for i, device in enumerate(region.devices.resources):
                if device.kind != "svg" or (j, region.network.buses.index(device.bus)) not in component.axes:
                    continue
                present = states[j].q_mvar[i]
                cap = max(0., device.s_mva**2 - states[j].p_mw[i]**2)**.5
                target = min(cap, device.q.high) if sign > 0 else max(-cap, device.q.low)
                available = max(0., sign * (target - present) * region.devices.alpha_q)
                if available:
                    moves.append(Movement(j, len(requests), i, available))
        requests.append(abs(point.pcc_q_mvar))
        signs.append(sign)
        selected.append((component, p, q, point))
    values = allocate(moves, budgets, requests)
    if reduce_loss:
        values = loss_ordered(members, selected, moves, np.asarray(budgets), values, signs)
    return {(m.region, m.device): x * signs[m.island] for m, x in zip(moves, values, strict=True)}
