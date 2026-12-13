# pyright: strict
"""Independent rectangular Newton AC object for E7 (not an interval proof).

Assembles nodal admittance and solves real/reactive power mismatch; it does not
reuse the production backward/forward sweep or its voltage centres.
"""

from math import isfinite

import numpy as np
from numpy.typing import NDArray

from .contracts_envelope import ACPointObservation, RadialEnvelope


def independent_ac_observation(
    network: RadialEnvelope,
    p_mw: tuple[float, ...],
    q_mvar: tuple[float, ...],
    *,
    residual_tolerance_pu: float = 1e-10,
    maximum_iterations: int = 50,
) -> ACPointObservation:
    n = len(network.buses)
    if (
        len(p_mw) != n
        or len(q_mvar) != n
        or not all(isfinite(x) for x in (*p_mw, *q_mvar))
    ):
        raise ValueError("independent AC demand axis/value invalid")
    if (
        residual_tolerance_pu <= 0
        or not isfinite(residual_tolerance_pu)
        or maximum_iterations < 1
    ):
        raise ValueError("invalid independent Newton tolerance/iteration cap")
    y = np.diag(1j * np.asarray(network.shunt_q_mvar, dtype=float) / network.base_mva)
    for branch in network.branches:
        z = complex(branch.r_pu, branch.x_pu)
        if z == 0:
            raise ValueError("independent AC requires nonzero branch impedance")
        i, j, tap = branch.parent, branch.child, branch.tap
        y[i, i] += 1 / z / tap**2
        y[j, j] += 1 / z
        y[i, j] -= 1 / z / tap
        y[j, i] -= 1 / z / tap
    pq = [i for i in range(n) if i != network.slack]
    demand = (np.asarray(p_mw) + 1j * np.asarray(q_mvar)) / network.base_mva
    voltage = np.full(n, complex(network.slack_voltage_pu), dtype=np.complex128)
    for branch in network.branches:
        voltage[branch.child] = voltage[branch.parent] / branch.tap
    m = len(pq)
    x = np.concatenate((voltage[pq].real, voltage[pq].imag))

    def mismatch(vector: NDArray[np.float64]) -> NDArray[np.float64]:
        v = voltage.copy()
        v[pq] = vector[:m] + 1j * vector[m:]
        error = (v * np.conj(y @ v) + demand)[pq]
        return np.concatenate((error.real, error.imag))

    for _ in range(maximum_iterations):
        f = mismatch(x)
        if not m or float(np.max(np.abs(f))) <= residual_tolerance_pu:
            break
        jac = np.empty((2 * m, 2 * m), dtype=float)
        for j in range(2 * m):
            h = 1e-6 * max(1.0, abs(float(x[j])))
            plus, minus = x.copy(), x.copy()
            plus[j] += h
            minus[j] -= h
            jac[:, j] = (mismatch(plus) - mismatch(minus)) / (2 * h)
        try:
            direction = np.linalg.solve(jac, -f)
        except np.linalg.LinAlgError as exc:
            raise ValueError("singular independent AC Jacobian") from exc
        norm = float(np.max(np.abs(f)))
        for scale in (1.0, 0.5, 0.25, 0.125, 0.0625, 0.03125):
            trial = x + scale * direction
            if float(np.max(np.abs(mismatch(trial)))) < norm:
                x = trial
                break
        else:
            raise ValueError("independent AC Newton line search failed")
    if m and float(np.max(np.abs(mismatch(x)))) > residual_tolerance_pu:
        raise ValueError("independent AC iteration budget exhausted")
    voltage[pq] = x[:m] + 1j * x[m:]
    if not np.isfinite(voltage).all() or np.min(np.abs(voltage)) < 1e-8:
        raise ValueError("invalid independent AC voltage solution")
    currents = tuple(
        (voltage[b.parent] / b.tap - voltage[b.child]) / complex(b.r_pu, b.x_pu)
        for b in network.branches
    )
    slack = network.slack
    power = (
        voltage[slack] * np.conj((y @ voltage)[slack]) + demand[slack]
    ) * network.base_mva
    return ACPointObservation(
        voltage_pu=tuple(map(float, np.abs(voltage))),
        sending_mva=tuple(
            float(abs(voltage[b.parent] / b.tap * np.conj(i)) * network.base_mva)
            for b, i in zip(network.branches, currents, strict=True)
        ),
        receiving_mva=tuple(
            float(abs(voltage[b.child] * np.conj(i)) * network.base_mva)
            for b, i in zip(network.branches, currents, strict=True)
        ),
        pcc_p_mw=float(power.real),
        pcc_q_mvar=float(power.imag),
    )
