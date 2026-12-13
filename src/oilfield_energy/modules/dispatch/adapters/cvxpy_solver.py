"""CVXPY solver selection and fallback for convex dispatch subproblems."""

from functools import lru_cache
from typing import Protocol

import cvxpy as cp


class _ConvexProblem(Protocol):
    @property
    def status(self) -> str | None: ...

    def solve(
        self,
        *,
        solver: str,
        warm_start: bool,
        eps_abs: float = ...,
        eps_rel: float = ...,
        max_iter: int = ...,
        eps: float = ...,
        max_iters: int = ...,
    ) -> object: ...


@lru_cache(maxsize=1)
def installed_solvers() -> frozenset[str]:
    """Discover once per interpreter; environment changes require a new worker."""
    return frozenset(cp.installed_solvers())


def solve_convex_problem(problem: _ConvexProblem, preferred_solver: str) -> None:
    installed = installed_solvers()
    candidates = [preferred_solver, "CLARABEL", "OSQP", "SCS"]
    errors: list[str] = []
    for solver in dict.fromkeys(candidates):
        if solver not in installed:
            continue
        try:
            if solver == "OSQP":
                problem.solve(
                    solver=solver,
                    warm_start=True,
                    eps_abs=1e-6,
                    eps_rel=1e-6,
                    max_iter=30_000,
                )
            elif solver == "SCS":
                problem.solve(solver=solver, warm_start=True, eps=1e-5, max_iters=20_000)
            else:
                problem.solve(solver=solver, warm_start=True)
            if problem.status in {cp.OPTIMAL, cp.OPTIMAL_INACCURATE}:
                return
            errors.append(f"{solver}: {problem.status}")
        except Exception as exc:  # pragma: no cover - only used when a solver backend fails
            errors.append(f"{solver}: {exc}")
    raise RuntimeError("convex solver failed; " + "; ".join(errors))
