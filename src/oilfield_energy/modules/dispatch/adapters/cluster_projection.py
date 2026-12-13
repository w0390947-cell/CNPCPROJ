"""CVXPY projection of regional PCC references onto the cluster envelope."""

from collections.abc import Callable
from math import acos, tan
from typing import cast

import cvxpy as cp
import numpy as np
from numpy.typing import NDArray

from ..contracts_coordination import ADMMConfig
from .cvxpy_solver import solve_convex_problem

_sum_by_axis = cast(Callable[[cp.Expression, int], cp.Expression], getattr(cp, "sum"))
_difference = cast(Callable[[cp.Expression], cp.Expression], getattr(cp, "diff"))
_squared_norm = cast(Callable[[cp.Expression], cp.Expression], getattr(cp, "sum_squares"))


class ClusterProjection:
    def __init__(
        self,
        *,
        steps: int,
        lower: NDArray[np.float64],
        upper: NDArray[np.generic],
        import_limit_mw: float,
        peak_cost_cny_per_mw: float,
        ramp_cost_cny_per_mw: float,
        config: ADMMConfig,
        network_reference: tuple[NDArray[np.generic], NDArray[np.generic]] | None,
    ) -> None:
        self.config = config
        self.M, self.T = len(upper), steps
        shape = (self.M, self.T)
        self.v_p = cp.Parameter(shape)
        self.v_q = cp.Parameter(shape)
        self.z_p = cp.Variable(shape, name="cluster_z_p")
        self.z_q = cp.Variable(shape, name="cluster_z_q")
        self.peak = cp.Variable(nonneg=True, name="cluster_peak")
        aggregate_p = _sum_by_axis(self.z_p, 0)
        aggregate_q = _sum_by_axis(self.z_q, 0)
        pf_tan = tan(acos(config.aggregate_pf_target))
        margins = config.aggregate_pf_margin_mvar or (0.0,) * steps
        if len(margins) != steps:
            raise ValueError("aggregate PF margins must cover this planning window")
        pf_margin = np.asarray(margins, dtype=float)
        self.lower = cp.Parameter(shape, value=lower.copy())
        constraints: list[cp.Constraint] = [
            self.z_p >= self.lower,
            cast(cp.Constraint, self.z_p <= upper),
            aggregate_p <= import_limit_mw,
            aggregate_q <= pf_tan * aggregate_p - pf_margin,
            -aggregate_q <= pf_tan * aggregate_p - pf_margin,
            self.peak >= aggregate_p,
        ]
        if network_reference is not None:
            p_mw, q_mvar = network_reference
            constraints.extend([self.z_p == p_mw, self.z_q == q_mvar])
        self.coordination_cost_expression = peak_cost_cny_per_mw * self.peak + (
            ramp_cost_cny_per_mw * cp.norm1(_difference(aggregate_p)) if steps > 1 else 0.0
        )
        objective = (
            0.5
            * config.rho
            * (_squared_norm(self.z_p - self.v_p) + _squared_norm(self.z_q - self.v_q))
            + self.coordination_cost_expression
        )
        self.problem = cp.Problem(cp.Minimize(objective), constraints)
        if not self.problem.is_dpp():
            raise ValueError("cluster parameterized model must be DPP")

    def project(
        self, v_p: NDArray[np.generic], v_q: NDArray[np.generic]
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        self.v_p.value = v_p
        self.v_q.value = v_q
        solve_convex_problem(self.problem, self.config.solver)
        if self.z_p.value is None or self.z_q.value is None:
            raise RuntimeError("cluster projection returned no solution")
        return np.array(self.z_p.value, dtype=float, copy=True), np.array(
            self.z_q.value, dtype=float, copy=True
        )
