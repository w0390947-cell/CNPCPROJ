"""Minute command experiment using the installed response and state transition."""

import numpy as np

from oilfield_energy.modules.resources.api import execute_tube_command
from oilfield_energy.modules.resources.contracts import MultiDeviceState, TubeCommand

from .ac import dispatch, sweep, check


def build(op, groups, storage, margin, iterations):
    net = op.network
    d = len(op.devices)
    t = np.arange(op.study.periods * 15 + 1)

    def expand(y):
        return np.interp(t, np.arange(len(y)) * 15, y)

    loads = {r.bus_id: expand(r.values) for r in op.plant.load_p}
    reactive = {r.bus_id: expand(r.values) for r in op.plant.load_q}
    demand = np.column_stack([loads[b] for b in net.buses])
    qload = np.column_stack([reactive[b] for b in net.buses])
    available = np.zeros((len(t), d))
    renew = list(op.wind) + list(op.pv)
    for i in renew:
        available[:, i] = expand(op.availability[op.devices[i].resource_id]) * (
            1 - op.sampling.renewable_fraction
        )
    # Compute targets from published curves only. Initial wind and solar are current observations.
    _, p, q = dispatch(
        op,
        groups,
        demand * (1 - op.sampling.load_fraction),
        qload,
        available,
        storage,
        margin,
        iterations,
        True,
    )
    opening = op.external(0).samples[0]
    initial = [opening.available_mw[i] if i in renew else 0.0 for i in range(d)]
    state = MultiDeviceState(
        p_mw=tuple(initial),
        q_mvar=tuple(op.reactive_setpoints),
        storage_energy_mwh={b.id: b.initial_mwh for b in op.study.storage},
    )
    model = op.model
    ramp = np.asarray([r.ramp_p_mw for r in op.devices])
    alpha = np.asarray([r.alpha_p for r in op.devices])
    pmax = np.asarray([r.p.high for r in op.devices])
    pmin = np.asarray([r.p.low for r in op.devices])
    qmax = np.asarray([r.q.high for r in op.devices])
    qmin = np.asarray([r.q.low for r in op.devices])
    # Leave headroom for braking when the forecast falls to zero.
    for k in range(len(t) - 2, -1, -1):
        next_p = p[renew, k + 1]
        bound = np.maximum(next_p, model.settling_resolution * 0.99) / (
            1 - alpha[renew]
        )
        p[renew, k] = np.minimum(
            p[renew, k], np.minimum(next_p + 0.97 * ramp[renew], bound)
        )
    trajectory = np.zeros((len(t), 2, d))
    commands = np.zeros((len(t) - 1, 2, d))
    trajectory[0] = [state.p_mw, state.q_mvar]
    for k in range(len(t) - 1):
        x, y = trajectory[k]
        target = p[:, k + 1]
        u = x + np.clip(target - x, -0.999 * ramp, 0.999 * ramp) / alpha
        u = np.clip(u, pmin, pmax)
        u[renew] = np.minimum(
            u[renew], np.minimum(available[k, renew], available[k + 1, renew])
        )
        e = q[:, k + 1] - y
        e *= min(1.0, 0.97 * model.aggregate_q_ramp_mvar / max(abs(e).sum(), 1.0e-12))
        w = np.clip(y + e / model.alpha_q, qmin, qmax)
        cmd = TubeCommand(p_mw=tuple(u), q_mvar=tuple(w))
        commands[k] = [u, w]
        state = execute_tube_command(model, state, cmd)
        trajectory[k + 1] = [state.p_mw, state.q_mvar]
    for b in op.study.storage:
        if abs(state.storage_energy_mwh[b.id] - b.initial_mwh) > 1e-6:
            raise ArithmeticError((b.id, state.storage_energy_mwh[b.id]))
    return trajectory, commands


def local_caps(op, groups, trajectory, margin):
    """Per-minute PV ceilings using forecast envelopes and native wind following."""
    t = np.arange(1441) / 15

    def expand(y):
        return np.interp(t, np.arange(len(y)), y)

    limits = []
    for g in groups:
        load = sum(
            expand(s.values)
            for s in op.plant.load_p
            if op.network.buses.index(s.bus_id) in g.buses
        )
        wind = [i for i in g.renewables if i in op.wind]
        top = sum(
            (expand(op.availability[op.devices[i].resource_id]) for i in wind),
            np.zeros_like(t),
        )
        guarded = any(
            1 / b.tap >= op.network.voltage_max_pu - 1e-6
            for b in op.network.branches
            if b.child in g.buses
        )
        residual = (
            load * (1 - op.sampling.load_fraction)
            - top * (1 + op.sampling.renewable_fraction)
            - trajectory[:, 0, g.batteries].sum(1)
            - max(0.075 if guarded else 0, margin)
        )
        limits.append(np.minimum(residual[:-1], residual[1:]).clip(min=0))
    return np.array(limits)


def sample(op, data, ix, trajectory, groups=(), caps=None):
    observed = ix // op.sampling.step_seconds
    k = ix // 60
    fraction = (ix % 60)[:, None, None] / 60
    values = trajectory[k] * (1 - fraction) + trajectory[k + 1] * fraction
    p, q = values[:, 0, :].T, values[:, 1, :].T
    if caps is not None:
        p[list(op.wind)] = data["available"][observed][:, list(op.wind)].T
        for g, limit in zip(groups, caps, strict=True):
            solar = [i for i in g.renewables if i in op.pv]
            avail = data["available"][observed][:, solar].T
            p[solar] = avail * np.minimum(1, limit[k] / np.maximum(avail.sum(0), 1e-12))
    demand = data["load"][observed].T + 1j * data["q"][observed].T
    for i, bus in enumerate(op.coordinates):
        demand[bus] -= p[i] + 1j * q[i]
    ac = sweep(op.network, demand)
    check(op.network, demand, ac)
    return ac, p, q
