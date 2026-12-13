"""Evaluate all reactive perturbations with one PYPOWER nodal factorization."""

from functools import lru_cache
from math import sqrt

import numpy as np
from pypower.idx_bus import BS, BUS_I
from pypower.makeYbus import makeYbus
from scipy.sparse.linalg import splu


@lru_cache(maxsize=4)
def operators(base, branches, shunts):
    bus = np.zeros((len(shunts), 13))
    bus[:, BUS_I] = np.arange(len(shunts))
    bus[:, BS] = shunts
    edges = np.asarray(
        [
            [
                b.parent,
                b.child,
                b.r_pu,
                b.x_pu,
                0,
                b.rating_mva,
                b.rating_mva,
                b.rating_mva,
                b.tap,
                0,
                1,
                -360,
                360,
            ]
            for b in branches
        ]
    )
    nodal, sending, receiving = makeYbus(base, bus, edges)
    return (
        splu(nodal[1:, 1:].tocsc()),
        nodal[1:, 0].toarray(),
        sending,
        receiving,
        edges[:, 0].astype(int),
        edges[:, 1].astype(int),
        edges[:, 5, None],
    )


def batch_scores(grid, regions, axes, p, demand):
    """PQ nodes only. First row is a passive slack with exactly one shared line."""
    if (
        grid.slack != 0
        or p[0]
        or np.any(demand[0])
        or grid.shunt_q_mvar[0]
        or grid.branches[0].parent
        or any(b.parent == 0 for b in grid.branches[1:])
    ):
        raise ValueError("expected passive common source")
    base = grid.base_mva
    lu, slack, ys, yr, parents, children, ratings = operators(
        base, grid.branches, grid.shunt_q_mvar
    )
    loads = (-p[1:, None] + 1j * demand[1:]) / base
    voltage = np.full(demand.shape, complex(grid.slack_voltage_pu))
    for _ in range(100):
        updated = lu.solve(loads / voltage[1:].conj() - slack * grid.slack_voltage_pu)
        delta = np.max(np.abs(updated - voltage[1:]))
        voltage[1:] = updated
        if delta < 1e-13:
            break
    else:
        raise ValueError("batch fixed point did not converge")
    source = base * voltage[parents] * (ys @ voltage).conj()
    sink = -base * voltage[children] * (yr @ voltage).conj()
    v = np.abs(voltage)
    rows = [
        v - grid.voltage_min_pu,
        grid.voltage_max_pu - v,
        ratings - np.maximum(np.abs(source), np.abs(sink)),
    ]

    def limits(g, power):
        rows.extend([power.real - g.pcc_min_mw, g.pcc_max_mw - power.real])
        if g.enforce_power_factor:
            cap = 0.96 * power.real * sqrt(1 / g.pf_min**2 - 1)
            rows.extend([cap - power.imag, cap + power.imag])

    limits(grid, source[0])
    for r, (_, i) in zip(regions, axes, strict=True):
        g = r.network
        roots = [i + j for j, b in enumerate(g.branches) if b.parent == g.slack]
        rows.extend(sink[i + j].real for j in r.required_receiving_branches)
        limits(g, source[roots].sum(axis=0))
    return np.vstack(rows)


def sensitivity(grid, regions, axes, p, q, controls, delta, at):
    n = len(controls)
    demand = np.repeat(q[:, None], n + 1, axis=1)
    indices = [c[2] for c in controls]
    np.add.at(demand, indices, -delta[:, None])
    demand[indices, np.arange(1, n + 1)] -= 1e-4
    values = batch_scores(grid, regions, axes, p, demand)
    if not np.allclose(values[:, 0], at, atol=1e-7, rtol=0):
        raise ValueError("admittance and radial margins disagree")
    return (values[:, 1:] - values[:, :1]) / 1e-4
