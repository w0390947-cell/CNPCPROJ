"""Sparse linear-model assembly and the open-source HiGHS MILP call."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import nullcontext
from math import inf as INF
from typing import Protocol, cast

import numpy as np
from numpy.typing import NDArray

# These public SciPy constructors and the MILP call lack installed type stubs.
from scipy import optimize, sparse  # pyright: ignore[reportMissingTypeStubs]

from oilfield_energy.kernel.observability import ExecutionObserver


class HighsOutcome(Protocol):
    """Subset of SciPy's OptimizeResult used by legacy dispatch extraction.

    The objective is available with a feasible incumbent. The MIP gap may be
    absent for unsuccessful or continuous-only outcomes.
    """

    @property
    def x(self) -> NDArray[np.float64] | None: ...

    @property
    def fun(self) -> float: ...

    @property
    def success(self) -> bool: ...

    @property
    def status(self) -> int: ...

    @property
    def message(self) -> str: ...


class _Milp(Protocol):
    def __call__(
        self,
        c: NDArray[np.float64],
        *,
        integrality: NDArray[np.signedinteger],
        bounds: object,
        constraints: object,
        options: dict[str, bool | float],
    ) -> HighsOutcome: ...


_FloatVector = NDArray[np.float64]
_Bounds = Callable[[_FloatVector, _FloatVector], object]
_LinearConstraint = Callable[[object, _FloatVector, _FloatVector], object]


class HighsLinearModel:
    """Accumulate a sparse linear program with stable variable and row ordering."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self.c: list[float] = []
        self.lb: list[float] = []
        self.ub: list[float] = []
        self.integrality: list[int] = []
        self.rows: list[dict[int, float]] = []
        self.row_lb: list[float] = []
        self.row_ub: list[float] = []
        self.row_names: list[str] = []

    def var(
        self,
        name: str,
        lb: float = -INF,
        ub: float = INF,
        objective: float = 0.0,
        integer: bool = False,
    ) -> int:
        idx = len(self.names)
        self.names.append(name)
        self.c.append(float(objective))
        self.lb.append(float(lb))
        self.ub.append(float(ub))
        self.integrality.append(1 if integer else 0)
        return idx

    def constraint(
        self,
        terms: Mapping[int, float],
        lb: float = -INF,
        ub: float = INF,
        name: str = "",
    ) -> None:
        cleaned = {idx: float(value) for idx, value in terms.items() if abs(value) > 1e-12}
        self.rows.append(cleaned)
        self.row_lb.append(float(lb))
        self.row_ub.append(float(ub))
        self.row_names.append(name)

    def solve(
        self,
        time_limit_seconds: float = 180.0,
        mip_gap: float = 1e-4,
        *,
        trace: ExecutionObserver | None = None,
        presolve: bool = True,
    ) -> HighsOutcome:
        row_idx: list[int] = []
        col_idx: list[int] = []
        values: list[float] = []
        for r, terms in enumerate(self.rows):
            for c, value in terms.items():
                row_idx.append(r)
                col_idx.append(c)
                values.append(value)
        matrix = sparse.coo_matrix(
            (values, (row_idx, col_idx)),
            shape=(len(self.rows), len(self.names)),
            dtype=float,
        ).tocsr()
        if trace is not None:
            trace.handoff("milp", "highs", "optimization_model")
        make_bounds = cast(_Bounds, optimize.Bounds)
        make_constraints = cast(_LinearConstraint, optimize.LinearConstraint)
        solve_milp = cast(_Milp, optimize.milp)  # pyright: ignore[reportUnknownMemberType]
        with trace.span("highs") if trace is not None else nullcontext():
            result = solve_milp(
                c=np.asarray(self.c),
                integrality=np.asarray(self.integrality),
                bounds=make_bounds(np.asarray(self.lb), np.asarray(self.ub)),
                constraints=make_constraints(
                    matrix, np.asarray(self.row_lb), np.asarray(self.row_ub)
                ),
                options={
                    "disp": False,
                    "time_limit": time_limit_seconds,
                    "mip_rel_gap": mip_gap,
                    "presolve": presolve,
                },
            )
        if trace is not None:
            trace.handoff("highs", "milp", "solver_status")
        return result
