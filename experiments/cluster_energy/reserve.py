"""Feeder scheduling with inter-knot delivery and a forward capacity reserve."""

import numpy as np
from scipy.optimize import linprog
from scipy.sparse import lil_matrix


def envelope(op, g):
    base = np.asarray(
        [
            sum(
                s.values[k]
                for s in op.plant.load_p
                if op.network.buses.index(s.bus_id) in g.buses
            )
            for k in range(op.study.periods)
        ]
    )
    av = np.array([op.availability[op.devices[i].resource_id] for i in g.renewables])
    return np.r_[base, base[-1]], np.column_stack((av, av[:, -1]))


def knots(op, g, margin, headroom=0.29, bill_ratio=None):
    if not g.batteries:
        return {}
    load, gen = envelope(op, g)
    count = len(load)
    num = len(g.batteries)
    # Three regional rows per knot: minimize imports, protect the receiving
    # limit and ensure discharge alone never drives power back through the root.
    m = count * (1 + 3 * num)
    a = lil_matrix((3 * count + 2 * (count - 1) * num, m))
    b = np.zeros(a.shape[0])
    eq = lil_matrix(((count - 1) * num, m))
    objective = np.zeros(m)
    price = np.r_[op.study.purchase_price, op.study.purchase_price[-1]]
    objective[:count] = 1 + 1.0e-6 * price
    objective[[0, count - 1]] *= 0.5
    cap = op.network.branches[g.root].rating_mva
    bounds = [(0, None)] * count
    for k in range(count):
        a[k, k] = -1
        b[k] = gen[:, k].sum() - load[k] - margin
        b[count + k] = (
            cap
            - headroom
            - load[k] * (1 + op.sampling.load_fraction)
            + gen[:, k].sum() * (1 - op.sampling.renewable_fraction)
        )
        b[2 * count + k] = load[k] * (1 - op.sampling.load_fraction) - margin
    for j, i in enumerate(g.batteries):
        unit = op.rows[i]
        r = op.devices[i]
        span = op.study.step_minutes
        limit = min(unit.power_mw * 0.80, r.ramp_p_mw * span / 2)
        for k in range(count):
            c = count + 3 * (j * count + k)
            for h, sign in enumerate((1, 1, -1)):
                a[h * count + k, c : c + 2] = [sign, -sign]
            objective[c : c + 2] = 1.0e-4
            endpoint = k == 0 or k == count - 1
            bounds.extend([(0, 0 if endpoint else limit)] * 2)
            bounds.append(
                (unit.initial_mwh, unit.initial_mwh)
                if endpoint
                else (unit.minimum_mwh + 0.0001, unit.capacity_mwh - 0.0001)
            )
            if k:
                row = j * (count - 1) + k - 1
                eq[row, c + 2] = 1
                eq[row, c - 1] = -1
                for col in (c - 3, c):
                    eq[row, col : col + 2] = [
                        -unit.eta_charge * span / 120,
                        span / 120 / unit.eta_discharge,
                    ]
                for h, sign in enumerate((1, -1)):
                    z = 3 * count + 2 * row + h
                    f = 1 / (r.alpha_p * span)
                    a[z, c : c + 2] = [sign * f, -sign * f]
                    a[z, c - 3 : c - 1] = [sign * (1 - f), -sign * (1 - f)]
                    b[z] = unit.power_mw

    if bill_ratio is not None:
        # Per-feeder budget based only on published tariffs, gross forecasts
        # and the unmodified daily battery schedule. Ignore forecast losses.
        from scipy.sparse import vstack

        if not 0 <= bill_ratio <= 2:
            raise ValueError("invalid tariff target")
        tariff = np.asarray(op.study.purchase_price)
        weights = np.r_[
            0.5 * tariff[0], 0.5 * (tariff[1:] + tariff[:-1]), 0.5 * tariff[-1]
        ]
        fee = op.study.storage_throughput_cny_per_mwh
        bill = np.zeros(m)
        bill[:count] = weights
        credit = 0.0
        for j, i in enumerate(g.batteries):
            path = np.asarray(op.rules.storage_schedule_mw[op.rows[i].id])
            credit += tariff @ path - fee * abs(path).sum()
            for k in range(count):
                c = count + 3 * (j * count + k)
                bill[c : c + 2] = fee * (0.5 if k in (0, count - 1) else 1.0)
        budget = (
            weights @ np.maximum(0, load - gen.sum(0) + margin) - credit * bill_ratio
        )
        a = vstack((a, bill.reshape(1, -1)), format="csr")
        b = np.r_[b, budget]

    def solve():
        sol = linprog(
            objective,
            A_ub=a.tocsr(),
            b_ub=b,
            A_eq=eq.tocsr(),
            b_eq=np.zeros(eq.shape[0]),
            bounds=bounds,
        )
        if not sol.success:
            raise ValueError(sol.message)
        return sol.x[count:].reshape(num, count, 3)

    sol = solve()
    # Refine the LP at the sign changes. A zero knot separates opposite directions.
    for j in range(num):
        power = sol[j, :, 1] - sol[j, :, 0]
        for k in range(count):
            c = count + 3 * (j * count + k)
            if abs(power[k]) < 1.0e-8:
                bounds[c : c + 2] = [(0, 0)] * 2
            if k and power[k] * power[k - 1] < -1e-12:
                off = c if abs(power[k]) <= abs(power[k - 1]) else c - 3
                bounds[off : off + 2] = [(0, 0)] * 2
            bounds[c + int(power[k] < 0)] = (0, 0)
    sol = solve()
    out = {}
    for j, i in enumerate(g.batteries):
        unit = op.rows[i]
        r = op.devices[i]
        p = np.interp(
            np.arange((count - 1) * span + 1) / span,
            np.arange(count),
            sol[j, :, 1] - sol[j, :, 0],
        )
        mid = (p[1:] + p[:-1]) / 2
        e = (
            unit.initial_mwh
            + np.cumsum(
                np.maximum(-mid, 0) * unit.eta_charge
                - np.maximum(mid, 0) / unit.eta_discharge
            )
            / 60
        )
        cmd = p[:-1] + np.diff(p) / r.alpha_p
        if (
            min(e) < unit.minimum_mwh - 1e-7
            or max(e) > unit.capacity_mwh + 1e-7
            or abs(e[-1] - unit.initial_mwh) > 1e-7
            or np.any(p[1:] * p[:-1] < -1e-10)
            or abs(cmd).max() > unit.power_mw + 1e-7
            or abs(np.diff(p)).max() > r.ramp_p_mw + 1e-7
        ):
            raise ValueError(
                (
                    r.resource_id,
                    min(e),
                    max(e),
                    e[-1],
                    min(p[1:] * p[:-1]),
                    max(abs(cmd)),
                    max(abs(np.diff(p))),
                )
            )
        out[i] = p
    return out
