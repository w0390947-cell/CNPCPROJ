"""A continuous restriction used only to propose a primal point to SCIP."""

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal, Protocol, cast

import clarabel  # pyright: ignore[reportMissingTypeStubs]
import numpy as np
from numpy.typing import NDArray
from pyscipopt import Expr, Model, Variable
from pyscipopt.scip import Solution
from scipy import sparse  # pyright: ignore[reportMissingTypeStubs]

from .interval_incumbent import submit_original_point

Scalar = Expr | float
FloatVector = NDArray[np.float64]
StorageModes = dict[tuple[str, int], bool]  # (storage ID, absolute minute boundary) -> charging
StoragePowerColumns = dict[tuple[str, int], tuple[Variable, Variable]]


class _Settings(Protocol):
    verbose: bool
    max_threads: int
    tol_feas: float
    tol_gap_abs: float
    tol_gap_rel: float
    time_limit: float


class _Result(Protocol):
    x: list[float]
    status: object


class _Solver(Protocol):
    def solve(self) -> _Result: ...


class _Status(Protocol):
    Solved: object
    AlmostSolved: object


class _Clarabel(Protocol):
    """Public native interfaces used by the starting point calculation."""

    DefaultSettings: Callable[[], _Settings]
    DefaultSolver: Callable[
        [sparse.csc_matrix, FloatVector, sparse.csc_matrix, FloatVector, list[object], _Settings],
        _Solver,
    ]
    NonnegativeConeT: Callable[[int], object]
    SecondOrderConeT: Callable[[int], object]
    ZeroConeT: Callable[[int], object]
    SolverStatus: _Status


class _StackCSC(Protocol):
    def __call__(
        self, blocks: list[sparse.csc_matrix], *, format: Literal["csc"]
    ) -> sparse.csc_matrix: ...


_clarabel = cast(_Clarabel, clarabel)
DefaultSolver = _clarabel.DefaultSolver
_stack_csc = cast(_StackCSC, sparse.vstack)  # pyright: ignore[reportUnknownMemberType]


@dataclass(frozen=True)
class ConicStartSettings:
    max_threads: int = 1
    tol_feas: float = 1e-11
    tol_gap_abs: float = 1e-9
    tol_gap_rel: float = 1e-10
    budget_fraction: float = 0.25


CONIC_START = ConicStartSettings()


@dataclass
class _Rows:
    rhs: list[float] = field(default_factory=list[float])
    rows: list[int] = field(default_factory=list[int])
    columns: list[int] = field(default_factory=list[int])
    values: list[float] = field(default_factory=list[float])

    def add(self, terms: Iterable[tuple[int, float]], bound: float, sign: float = 1.0) -> None:
        row = len(self.rhs)
        self.rhs.append(bound)
        for index, coefficient in terms:
            self.rows.append(row)
            self.columns.append(index)
            self.values.append(sign * coefficient)

    def affine(self, expression: Scalar, sign: int, by_index: dict[int, int]) -> None:
        # Store A x + s = b. For a cone row, s equals the affine expression.
        if isinstance(expression, (float, int)):
            self.add((), -sign * expression)
            return
        terms = expression.terms
        constant = sum(c for term, c in terms.items() if not term.vartuple)
        coefficients = (
            (by_index[term.vartuple[0].getIndex()], c) for term, c in terms.items() if term.vartuple
        )
        self.add(coefficients, -sign * constant, sign)

    def matrix(self, size: int) -> sparse.csc_matrix:
        return sparse.csc_matrix(
            (self.values, (self.rows, self.columns)), shape=(len(self.rhs), size), dtype=float
        )


def _solve_cones(
    matrix: sparse.csc_matrix,
    rhs: FloatVector,
    objective: FloatVector,
    cones: list[object],
    deadline: float,
) -> FloatVector | None:
    settings = _clarabel.DefaultSettings()
    settings.verbose = False
    settings.max_threads = CONIC_START.max_threads
    settings.tol_feas = CONIC_START.tol_feas
    settings.tol_gap_abs = CONIC_START.tol_gap_abs
    settings.tol_gap_rel = CONIC_START.tol_gap_rel
    remaining = deadline - monotonic()
    if remaining <= 0:
        return None
    settings.time_limit = remaining
    n = len(objective)
    try:
        solver = DefaultSolver(sparse.csc_matrix((n, n)), objective, matrix, rhs, cones, settings)
        candidate = solver.solve()
    except Exception as error:
        # The native wrapper can raise a plain Exception on initialization failure.
        logging.getLogger(__name__).warning("Conic start unavailable: %s", error)
        return None
    if candidate.status not in (_clarabel.SolverStatus.Solved, _clarabel.SolverStatus.AlmostSolved):
        return None
    values: FloatVector = np.asarray(candidate.x)
    return values if np.isfinite(values).all() else None


class IntervalConicStart:
    """Register conic rows at their original binding site; copy linear rows from SCIP."""

    def __init__(
        self,
        prices: tuple[float, ...],
        previous: StorageModes,
        *,
        charge_periods: tuple[bool, ...] | None = None,
        feasibility_only: bool = False,
    ) -> None:
        if charge_periods is None:
            peak = prices[-1]
            charge = [False] * len(prices)
            for t in reversed(range(len(prices))):
                charge[t] = prices[t] < peak
                peak = max(peak, prices[t])
            charge_periods = tuple(charge)
        self.charge = charge_periods
        self.previous = previous
        self.feasibility_only = feasibility_only
        self.fixed: dict[int, float] = {}
        self.cones: dict[int, tuple[Scalar, ...]] = {}
        self.equalities: dict[int, Scalar] = {}
        self.powers: StoragePowerColumns = {}

    def storage_mode(
        self,
        key: str,
        minute: int,
        period: int,
        *,
        previous_charge: bool | None,
        mode: Variable,
        charge_mode: bool,
        positive: Variable,
        negative: Variable,
    ) -> bool:
        charge = self.previous.get((key, minute), self.charge[period])
        self.fixed[mode.getIndex()] = float(charge == charge_mode)
        self.fixed[(positive if charge else negative).getIndex()] = 0.0
        if previous_charge is not None and charge != previous_charge:
            # With a zero boundary between opposite signs the trapezoid is exact.
            self.fixed[(negative if charge else positive).getIndex()] = 0.0
        self.powers[key, minute] = positive, negative
        return charge

    def include(self, other: "IntervalConicStart") -> None:
        """Include another region's rows in the same SCIP model and joint candidate."""
        self.fixed.update(other.fixed)
        self.cones.update(other.cones)
        self.equalities.update(other.equalities)

    def submit(self, model: Model, deadline: float) -> bool:
        """Clarabel proposes values only. Bounds, cost and status come from the full model."""
        if monotonic() >= deadline:
            return False
        variables = sorted(model.getVars(transformed=False), key=lambda var: var.getIndex())
        size = len(variables)
        by_index = {var.getIndex(): i for i, var in enumerate(variables)}
        low = np.array([var.getLbOriginal() for var in variables])
        high = np.array([var.getUbOriginal() for var in variables])
        for index, value in self.fixed.items():
            i = by_index[index]
            if not low[i] <= value <= high[i]:
                return False
            low[i] = high[i] = value
        free = low != high
        eq, le, soc = _Rows(), _Rows(), _Rows()
        dimensions: list[object] = []

        for row in model.getConss(transformed=False):
            if monotonic() >= deadline:
                return False
            key = row.ptr()
            if key in self.cones:
                cone = self.cones[key]
                dimensions.append(_clarabel.SecondOrderConeT(len(cone)))
                for expression in cone:
                    soc.affine(expression, -1, by_index)
            elif key in self.equalities:
                eq.affine(self.equalities[key], 1, by_index)
            elif row.getConshdlrName() == "linear":
                terms = [
                    (by_index[var.getIndex()], coefficient)
                    for var, coefficient in zip(
                        model.getConsVars(row), model.getConsVals(row), strict=True
                    )
                ]
                lhs, rhs = model.getLhs(row), model.getRhs(row)
                if lhs == rhs:
                    eq.add(terms, rhs)
                else:
                    if not model.isInfinity(-lhs):
                        le.add(terms, -lhs, -1)
                    if not model.isInfinity(rhs):
                        le.add(terms, rhs)
            else:
                return False
        for i, var in enumerate(variables):
            if not free[i]:
                continue
            if var.vtype() != "CONTINUOUS":
                return False
            if not model.isInfinity(-low[i]):
                le.add(((i, -1),), -float(low[i]))
            if not model.isInfinity(high[i]):
                le.add(((i, 1),), float(high[i]))
        if not free.any() or monotonic() >= deadline:
            return False
        blocks = (eq, le, soc)
        matrix = _stack_csc([rows.matrix(size) for rows in blocks], format="csc")
        fixed_rows = cast(FloatVector, matrix[:, ~free] @ low[~free])
        rhs = np.concatenate([rows.rhs for rows in blocks]) - fixed_rows
        matrix = sparse.csc_matrix(cast(sparse.csc_matrix, matrix[:, free]))
        if self.feasibility_only:
            objective = np.zeros(int(free.sum()))
        else:
            objective = np.array([var.getObj() for var in variables])[free]
            if model.getObjectiveSense() == "maximize":
                objective = -objective
        cones = [
            _clarabel.ZeroConeT(len(eq.rhs)),
            _clarabel.NonnegativeConeT(len(le.rhs)),
            *dimensions,
        ]
        candidate = _solve_cones(matrix, rhs, objective, cones, deadline)
        if candidate is None:
            return False
        values = low.copy()
        values[free] = candidate
        clipped = np.clip(values, low, high)
        if submit_original_point(model, variables, clipped):
            return True
        # Clipping individual bounds can break a coupled constraint.
        if monotonic() >= deadline or np.array_equal(values, clipped):
            return False
        return submit_original_point(model, variables, values)


def bind_current_cone(
    model: Model,
    p: Scalar,
    q: Scalar,
    voltage: Scalar,
    current: Scalar,
    start: IntervalConicStart | None,
    *,
    name: str = "",
) -> None:
    row = model.addCons(p * p + q * q <= voltage * current, name=name)
    if start is not None:
        start.cones[row.ptr()] = (voltage + current, 2 * p, 2 * q, voltage - current)


def apparent_limit(
    model: Model, p: Scalar, q: Scalar, limit: float, start: IntervalConicStart | None
) -> None:
    row = model.addCons(p**2 + q**2 <= limit**2)
    if start is not None:
        start.cones[row.ptr()] = (limit, p, q)


def solved_storage_modes(
    model: Model, solution: Solution, powers: StoragePowerColumns
) -> StorageModes:
    modes: StorageModes = {}
    for key, (positive, negative) in powers.items():
        net = model.getSolVal(solution, positive) - model.getSolVal(solution, negative)
        if abs(net) > model.feastol():
            modes[key] = net < 0
    return modes
