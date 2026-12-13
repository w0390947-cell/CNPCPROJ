"""First-stage feeder portfolios: published inputs only, no realized weather."""

from dataclasses import dataclass

import numpy as np
from scipy.optimize import linprog
from scipy.sparse import lil_matrix


@dataclass
class Feeder:
    root: int
    buses: list[int]
    renewables: list[int]
    batteries: list[int]
    svgs: list[int]


def split(op):
    net = op.network
    groups = {}
    owners = {}
    for k, b in enumerate(net.branches):
        if b.parent == net.slack:
            groups[k] = Feeder(k, [], [], [], [])
            owners[b.child] = k
        else:
            owners[b.child] = owners[b.parent]
        groups[owners[b.child]].buses.append(b.child)
    for i, r in enumerate(op.devices):
        group = groups[owners[op.coordinates[i]]]
        if r.kind in ("wind", "pv"):
            group.renewables.append(i)
        elif r.kind == "storage":
            group.batteries.append(i)
        elif r.kind == "svg":
            group.svgs.append(i)
        else:
            raise ValueError(r.kind)
    return list(groups.values())


def nominal(op, group):
    """Piecewise linear published series, exactly averaged at left second samples."""
    demand = sum(
        np.asarray(s.values)
        for s in op.plant.load_p
        if op.network.buses.index(s.bus_id) in group.buses
    )
    power = sum(
        (
            np.asarray(op.availability[op.devices[i].resource_id])
            for i in group.renewables
        ),
        start=np.zeros_like(demand),
    )

    def average(series):
        return np.interp(
            (np.arange(len(series) * 15) + 29.5 / 60) / 15,
            np.arange(len(series)),
            series,
        )

    return average(demand), average(power)


def shape(span, alpha, ramp, power):
    # Trapezoids return to zero on slot boundaries. Each endpoint respects command
    # reachability for a first-order device in BOTH directions, including braking.
    k = np.arange(span + 1)
    end = np.minimum(np.minimum(k, span - k) * min(alpha * power, ramp), power)
    endpoints = end.copy()
    for j in range(1, span):
        endpoints[j] = min(endpoints[j], endpoints[j - 1] * (1 - alpha) + alpha * power)
    for j in range(span - 1, 0, -1):
        if alpha < 1:
            endpoints[j] = min(
                endpoints[j], (endpoints[j + 1] + alpha * power) / (1 - alpha)
            )
    return endpoints


def plan(op, group, span, margin, *, economic=True):
    """Minimize purchases, then prefer low cost; eliminate mixed directions by SOC-preserving netting."""
    load, renewable = nominal(op, group)
    minutes = len(load)
    if minutes % span or span < 2:
        raise ValueError("invalid block")
    n = minutes // span
    units = group.batteries
    if not units:
        return {}
    by_id = {b.id: b for b in op.study.storage}
    bats = [by_id[op.devices[i].resource_id] for i in units]
    shapes = [
        shape(span, op.devices[i].alpha_p, op.devices[i].ramp_p_mw, b.power_mw)
        for i, b in zip(units, bats, strict=True)
    ]
    prices = np.repeat(op.study.purchase_price, 15)
    # Variables: nonnegative minute purchases, then (charge fraction, discharge
    # fraction, end MWh) per battery per block. Minimize the positive part.
    size = minutes + 3 * len(bats) * n
    a = lil_matrix((2 * minutes, size))
    rhs = np.r_[
        renewable - load - margin, load * (1 - op.sampling.load_fraction) - margin
    ]
    if rhs[minutes:].min() < 0:
        raise ValueError("insufficient feeder load for chosen margin")
    eq = lil_matrix((n * len(bats), size))
    targets = np.zeros(eq.shape[0])
    cost = np.zeros(size)
    cost[:minutes] = (1 + 1e-6 * prices if economic else prices) / 60
    bounds = [(0, None)] * minutes
    for j in range(minutes):
        a[j, j] = -1
    for i, b in enumerate(bats):
        rate = (shapes[i][:-1] + shapes[i][1:]) / 2
        hours = rate.sum() / 60
        for t in range(n):
            row = i * n + t
            c = minutes + 3 * row
            eq[row, c : c + 3] = [-hours * b.eta_charge, hours / b.eta_discharge, 1]
            if t:
                eq[row, c - 1] = -1
            else:
                targets[row] = b.initial_mwh
            soc = (
                (b.initial_mwh, b.initial_mwh)
                if t == n - 1
                else (b.minimum_mwh, b.capacity_mwh)
            )
            bounds.extend([(0, 1), (0, 1), soc])
            for h, power in enumerate(rate):
                j = t * span + h
                a[j, c : c + 2] = [power, -power]
                a[j + minutes, c : c + 2] = [-power, power]
            cost[c : c + 2] = (
                hours
                * op.study.storage_throughput_cny_per_mwh
                * (1e-6 if economic else 1)
            )
    sol = linprog(
        cost,
        A_ub=a.tocsr(),
        b_ub=rhs,
        A_eq=eq.tocsr(),
        b_eq=targets,
        bounds=bounds,
        method="highs",
    )
    if not sol.success:
        raise ValueError(sol.message)
    out = {}
    for i, b in enumerate(bats):
        c, d, _ = sol.x[minutes:].reshape(len(bats), n, 3)[i].T
        ratio = b.eta_charge * b.eta_discharge
        scale = np.maximum(d - c * ratio, 0) - np.maximum(c - d / ratio, 0)
        endpoints = np.r_[(scale[:, None] * shapes[i][None, :-1]).ravel(), 0.0]
        delta = np.diff(endpoints)
        r = op.devices[units[i]]
        command = endpoints[:-1] + delta / r.alpha_p
        if (
            abs(command).max() > b.power_mw + 1e-7
            or abs(delta).max() > r.ramp_p_mw + 1e-7
        ):
            raise ValueError("battery command or ramp invalid")
        avg = (endpoints[1:] + endpoints[:-1]) / 2
        if (endpoints[1:] * endpoints[:-1] < 0).any():
            raise ValueError("unmodelled sign crossing")
        soc = b.initial_mwh + np.cumsum(
            (np.maximum(-avg, 0) * b.eta_charge - np.maximum(avg, 0) / b.eta_discharge)
            / 60
        )
        if (
            min(soc) < b.minimum_mwh - 1e-7
            or max(soc) > b.capacity_mwh + 1e-7
            or abs(soc[-1] - b.initial_mwh) > 1e-7
        ):
            raise ValueError("inventory audit failed")
        out[units[i]] = endpoints
    return out
