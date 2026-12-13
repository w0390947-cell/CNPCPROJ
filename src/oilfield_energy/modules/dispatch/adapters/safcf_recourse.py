# pyright: strict
"""Convex storage recourse and dual supporting cuts for the SAFCF adaptation."""

from collections.abc import Sequence
from math import isfinite
from typing import Protocol, cast

import cvxpy as cp
import numpy as np

from ..contracts_safcf import RecourseEstimate, StorageRecourse


class _ScalarSolve(Protocol):
    value: float | None

    def solve(self, *, solver: str, tol_gap_abs: float, tol_feas: float) -> float: ...


class _ScalarDual(Protocol):
    dual_value: float | None


class _VectorValue(Protocol):
    value: Sequence[float] | None


class ConvexStorageRecourse:
    """No power network or minute response certificate is implied by this LP."""

    def __call__(self, request: StorageRecourse, energy_mwh: float) -> RecourseEstimate:
        if not isfinite(energy_mwh):
            raise ValueError("finite initial energy required")
        n = len(request.prices_cny_per_mwh)
        charge, discharge = cp.Variable(n, nonneg=True), cp.Variable(n, nonneg=True)
        energy = cp.Variable(n + 1)
        initial = energy[0] == energy_mwh
        constraints: list[cp.Constraint] = [
            initial,
            charge <= request.charge_limit_mw,
            discharge <= request.discharge_limit_mw,
            energy >= np.asarray(request.lower_energy_mwh),
            energy <= np.asarray(request.upper_energy_mwh),
            energy[1:]
            == energy[:-1]
            + request.step_hours
            * (request.eta_charge * charge - discharge / request.eta_discharge),
        ]
        objective = request.step_hours * sum(
            (
                price * (charge[k] - discharge[k])
                for k, price in enumerate(request.prices_cny_per_mwh)
            ),
            cp.Constant(0.0),
        )
        problem = cp.Problem(cp.Minimize(objective), constraints)
        solve = cast(_ScalarSolve, problem)
        try:
            solve.solve(solver="CLARABEL", tol_gap_abs=1e-8, tol_feas=1e-9)
        except cp.SolverError:
            return RecourseEstimate(status="unknown", energy_mwh=energy_mwh)
        value, dual = solve.value, cast(_ScalarDual, initial).dual_value
        if problem.status == cp.INFEASIBLE:
            return RecourseEstimate(status="infeasible", energy_mwh=energy_mwh)
        if (
            problem.status != cp.OPTIMAL
            or value is None
            or dual is None
            or not isfinite(value)
            or not isfinite(dual)
        ):
            return RecourseEstimate(status="unknown", energy_mwh=energy_mwh)
        energy_values = cast(_VectorValue, energy).value
        if energy_values is None or not isfinite(energy_values[1]):
            return RecourseEstimate(status="unknown", energy_mwh=energy_mwh)
        return RecourseEstimate(
            status="optimal",
            energy_mwh=energy_mwh,
            cost_cny=value,
            marginal_cny_per_mwh=-dual,
            first_next_energy_mwh=float(energy_values[1]),
        )
