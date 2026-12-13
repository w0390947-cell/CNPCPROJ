"""Causal two-stage wind/PV correction around a minute device trajectory.

The outer loop controls batteries and Q. No future weather is used. Every
other segment uses two measurements from the current noise interval.
"""

import numpy as np

from oilfield_energy.modules.resources.api import (
    actuator_segment_model,
    execute_tube_command,
)
from oilfield_energy.modules.resources.contracts import MultiDeviceState, TubeCommand

from .ac import sweep, check


def released_limit(k, nominal, measured, rating, rho, duration=15):
    # The only measurement reads are indexed k-2 and k-3. Inputs are piecewise
    # linear baselines times a piecewise linear fractional disturbance, capped.
    if not 0 < duration <= 30 - k % 30:
        raise ValueError("release must stay within one noise interval")
    t = np.arange(k, k + duration + 1)
    lower = nominal[t] * (1 - rho)
    if k % 30 >= 3:
        a, b = k - 3, k - 2
        certain = (
            (nominal[a] > 1e-5)
            & (nominal[b] > 1e-5)
            & (measured[a] < rating - 1e-8)
            & (measured[b] < rating - 1e-8)
        )
        ra = measured[a] / np.maximum(nominal[a], 1e-10)
        rb = measured[b] / np.maximum(nominal[b], 1e-10)
        derived = nominal[t] * (rb + (t - b)[:, None] * (rb - ra)) - 1e-8
        lower[:, certain] = np.maximum(lower[:, certain], derived[:, certain])
    return np.minimum(lower, rating).min(axis=0)


def clock(first):
    if not 3 <= first < 30:
        raise ValueError("insufficient measurement history")
    ticks = np.arange(5761) * 15
    ticks[1::2] += first - 15
    return ticks


def revise(op, trajectory, data, groups, margin, protect=True, first=15):
    if op.sampling.correlation_seconds != 30 or op.sampling.step_seconds != 1:
        raise ValueError(
            "This policy requires 30-second interpolated noise and 1-second samples"
        )
    ids = tuple(op.wind) + tuple(op.pv)
    models = [actuator_segment_model(op.model, ids, n) for n in (first, 30 - first)]
    ticks = clock(first)
    seconds = np.arange(86401)
    nominal = np.column_stack(
        [
            np.interp(
                seconds / 900, np.arange(96), op.availability[op.devices[i].resource_id]
            )
            for i in ids
        ]
    )
    measured = data["available"][:, list(ids)]
    # Only the published load and battery path define the per-feeder cap.
    limits = []
    for g in groups:
        indices = [ids.index(i) for i in g.renewables]
        load = sum(
            np.interp(ticks / 900, np.arange(96), s.values)
            for s in op.plant.load_p
            if op.network.buses.index(s.bus_id) in g.buses
        )
        battery = np.interp(
            ticks / 60,
            np.arange(1441),
            trajectory[:, 0, g.batteries].sum(axis=1),
        )
        guarded = any(
            1 / b.tap >= op.network.voltage_max_pu - 1e-6
            for b in op.network.branches
            if b.child in g.buses
        )
        cap = (
            load * (1 - op.sampling.load_fraction)
            - battery
            - max(margin, 0.075 if guarded else 0.0)
        )
        limits.append((indices, cap))
    pmax = np.array([r.p.high for r in models[0].resources])
    factors = [np.array([r.alpha_p for r in m.resources]) for m in models]
    limits_p = [np.array([r.ramp_p_mw for r in m.resources]) for m in models]
    state = MultiDeviceState(
        p_mw=tuple(trajectory[0, 0, list(ids)]),
        q_mvar=(0.0,) * len(ids),
        storage_energy_mwh={},
    )
    path = np.empty((5761, len(ids)))
    path[0] = state.p_mw
    commands = np.empty_like(path[:-1])
    # A backward braking curve to the firm endpoint. A small control reserve
    # covers settlement near a zero-availability breakpoint.
    ceilings = nominal[ticks] * (1 - op.sampling.renewable_fraction)
    for k in range(5759, -1, -1):
        model, alpha, ramps = models[k % 2], factors[k % 2], limits_p[k % 2]
        ceilings[k] = np.minimum(
            ceilings[k],
            np.minimum(
                ceilings[k + 1] + 0.98 * ramps,
                np.maximum(ceilings[k + 1], 0.99 * model.settling_resolution)
                / (1 - alpha),
            ),
        )
    for j in range(5760):
        model, alpha, ramps = models[j % 2], factors[j % 2], limits_p[j % 2]
        last = path[j]
        top = released_limit(
            ticks[j],
            nominal,
            measured,
            pmax,
            op.sampling.renewable_fraction,
            ticks[j + 1] - ticks[j],
        )
        step = np.maximum(0, np.minimum(0.985 * ramps, ramps - 0.000101))
        target = np.minimum(last + step, last + alpha * (top - last))
        ceiling = ceilings[j + 1]
        if j % 2:
            ceiling = (
                np.minimum(
                    ceilings[j + 2]
                    + np.maximum(
                        0, np.minimum(0.985 * limits_p[0], limits_p[0] - 0.000101)
                    ),
                    np.maximum(ceilings[j + 2], 0.99 * model.settling_resolution)
                    / (1 - factors[0]),
                )
                if j + 2 <= 5760
                else pmax
            )
            if protect:
                # Command headroom alone does not bound the realized endpoint.
                # Even on a falling curve the whole segment must fit its release.
                ceiling = np.minimum(ceiling, top)
                # A product of two affine ramps can dip below its chord by at
                # most |delta base * delta fractional noise|/4. Reserve twice
                # that amount at the end since the opening is already fixed.
                delta = abs(nominal[ticks[j + 1]] - nominal[ticks[j]])
                ceiling = np.maximum(
                    0,
                    ceiling
                    - ((30 - first) / 30) * delta * op.sampling.renewable_fraction,
                )
        target = np.minimum(target, ceiling)
        lower = np.maximum((1 - alpha) * last, last - step)
        target = np.maximum(target, lower)
        for ix, cap in limits:
            delta = target[ix] - lower[ix]
            excess = target[ix].sum() - cap[j + 1]
            if excess > 0:
                target[ix] -= delta * min(1.0, excess / max(1e-12, delta.sum()))
        u = np.clip(last + (target - last) / alpha, 0, top)
        # Close to the settling threshold the equipment snaps to the command.
        snap = abs((last - u) * (1 - alpha)) <= model.settling_resolution
        if protect:
            u[snap] = np.minimum(u[snap], target[snap])
        u[snap] = np.clip(
            u[snap], last[snap] - 0.99 * ramps[snap], last[snap] + 0.99 * ramps[snap]
        )
        u = np.clip(u, 0, top)
        cmd = TubeCommand(p_mw=tuple(u), q_mvar=state.q_mvar)
        state = execute_tube_command(model, state, cmd)
        path[j + 1] = state.p_mw
        commands[j] = u
    return path, commands


def sample(op, data, ix, trajectory, path, first=15):
    k = ix // 60
    f = (ix % 60)[:, None, None] / 60
    x = trajectory[k] * (1 - f) + trajectory[k + 1] * f
    ticks = clock(first)
    k = np.searchsorted(ticks, ix, side="right") - 1
    h = ((ix - ticks[k]) / (ticks[k + 1] - ticks[k]))[:, None]
    x[:, 0, list(op.wind) + list(op.pv)] = (1 - h) * path[k] + h * path[k + 1]
    p, q = x[:, 0, :].T, x[:, 1, :].T
    demand = data["load"][ix].T + 1j * data["q"][ix].T
    for i, bus in enumerate(op.coordinates):
        demand[bus] -= p[i] + 1j * q[i]
    ac = sweep(op.network, demand)
    check(op.network, demand, ac)
    return ac, p, q
