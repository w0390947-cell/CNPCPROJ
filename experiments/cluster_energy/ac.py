"""Batch steady-state checks, with the project's point solver as independent reference."""

import numpy as np
from oilfield_energy.modules.power_flow.api import radial_point_observation


def sweep(net, demand):
    v = np.full(demand.shape, complex(net.slack_voltage_pu))
    shunt = 1j * np.asarray(net.shunt_q_mvar)[:, None] / net.base_mva
    s = demand.conj() / net.base_mva
    lines = [(b.parent, b.child, b.tap, complex(b.r_pu, b.x_pu)) for b in net.branches]
    for _ in range(100):
        current = s / v.conj() + shunt * v
        for p, c, tap, _ in reversed(lines):
            current[p] += current[c] / tap
        previous = v.copy()
        for p, c, tap, z in lines:
            v[c] = v[p] / tap - z * current[c]
        if np.max(abs(previous - v)) < 1e-11:
            break
    else:
        raise ValueError("batch AC diverged")
    sending = np.array(
        [v[p] / tap * current[c].conj() * net.base_mva for p, c, tap, _ in lines]
    )
    receiving = np.array(
        [v[c] * current[c].conj() * net.base_mva for _, c, _, _ in lines]
    )
    pcc = v[net.slack] * current[net.slack].conj() * net.base_mva
    return pcc, abs(v), sending, receiving


def check(net, demand, solution):
    for k in sorted({0, demand.shape[1] // 2, demand.shape[1] - 1}):
        flow = radial_point_observation(
            net, tuple(demand.real[:, k]), tuple(demand.imag[:, k]), branch_powers=True
        )
        pcc, v, send, recv = solution
        for real, ref in (
            (pcc[k], complex(flow.pcc_p_mw, flow.pcc_q_mvar)),
            (v[:, k], flow.voltage_pu),
            (
                send[:, k],
                np.array(flow.sending_p_mw) + 1j * np.array(flow.sending_q_mvar),
            ),
            (
                recv[:, k],
                np.array(flow.receiving_p_mw) + 1j * np.array(flow.receiving_q_mvar),
            ),
        ):
            if not np.allclose(real, ref, atol=2e-8, rtol=0):
                raise ValueError("point check mismatch")


def dispatch(
    op, groups, load, reactive, available, storage, reserve, corrections, guard=False
):
    """Memoryless point-wise feedback experiment. No future weather across columns."""
    net = op.network
    demand = load.T + 1j * reactive.T
    axes = np.zeros_like(available.T)
    q = np.zeros_like(axes)
    for i, p in storage.items():
        axes[i] = p
        demand[op.coordinates[i]] -= p
    for group in groups:
        idx = group.renewables
        possible = available[:, idx].sum(1)
        guarded = guard and any(
            1 / b.tap >= net.voltage_max_pu - 1e-6
            for b in net.branches
            if b.child in group.buses
        )
        target = np.maximum(
            0, demand[group.buses].real.sum(0) - max(reserve, 0.075 if guarded else 0.0)
        )
        factor = np.clip(target / np.maximum(1e-12, possible), 0, 1)
        for i in idx:
            axes[i] = available[:, i] * factor
            demand[op.coordinates[i]] -= axes[i]
    # Keep signed PCC exchange close to unity PF by distributing terminal Q error.
    for _ in range(corrections):
        _, volts, _, recv = sweep(net, demand)
        for group in groups:
            ids = group.svgs
            if not ids:
                continue
            error = recv[group.root].imag
            if guard:
                # Reduce capacitive support where the highest local tap approaches its limit.
                peak = volts[group.buses].max(0)
                offset = np.clip((peak - net.voltage_max_pu + 0.00020) * 100, 0, 0.018)
                error = error - np.minimum(
                    offset, recv[group.root].real.clip(min=0) * 0.26
                )
            for i in ids:
                limits = op.devices[i].q
                new = np.clip(q[i] + error / len(ids), limits.low, limits.high)
                demand[op.coordinates[i]] -= 1j * (new - q[i])
                q[i] = new
    result = sweep(net, demand)
    check(net, demand, result)
    return result, axes, q
