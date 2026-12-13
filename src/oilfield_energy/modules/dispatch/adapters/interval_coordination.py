"""Select whole regional offers under a common set of coupling inequalities."""

from collections.abc import Callable
from dataclasses import dataclass
from math import fsum, isfinite
from time import monotonic
from typing import Protocol, cast

import numpy as np
from numpy.typing import NDArray

# SciPy does not ship stubs for these optimizer results and sparse constructors.
from scipy import optimize, sparse  # pyright: ignore[reportMissingTypeStubs]

from ..contracts import IntervalDispatchSolution, IntervalNoSolution
from .highs_model import HighsOutcome

_FloatArray = NDArray[np.float64]
_IndexArray = NDArray[np.intp]


class _SparseMatrix(Protocol):
    @property
    def shape(self) -> tuple[int, int]: ...

    def __neg__(self) -> "_SparseMatrix": ...


class _InequalityOutcome(Protocol):
    @property
    def marginals(self) -> _FloatArray: ...


class _LinearOutcome(HighsOutcome, Protocol):
    @property
    def ineqlin(self) -> _InequalityOutcome: ...


class _SolveLinear(Protocol):
    def __call__(
        self,
        c: _FloatArray,
        *,
        A_ub: _SparseMatrix,
        b_ub: tuple[float, ...],
        A_eq: _SparseMatrix,
        b_eq: _FloatArray,
        method: str,
        options: dict[str, float],
    ) -> _LinearOutcome: ...


class _SolveInteger(Protocol):
    def __call__(
        self,
        c: _FloatArray,
        *,
        integrality: _IndexArray,
        bounds: object,
        constraints: object,
        options: dict[str, float],
    ) -> HighsOutcome: ...


class _SparseStack(Protocol):
    def __call__(self, blocks: tuple[_SparseMatrix, ...], *, format: str) -> _SparseMatrix: ...


@dataclass(frozen=True)
class RegionalOffer:
    dispatch: IntervalDispatchSolution
    coupling: tuple[float, ...]
    objective: float


@dataclass(frozen=True)
class OfferRequest:
    prices: tuple[float, ...]
    budget: tuple[float, ...] | None = None
    phase_one: bool = False


def coordinate_offers(
    upper: tuple[float, ...],
    count: int,
    solve_region: Callable[[int, OfferRequest, float], RegionalOffer],
    deadline: float,
    *,
    tolerance: float,
    max_rounds: int = 8,
    clock: Callable[[], float] = monotonic,
) -> tuple[RegionalOffer, ...]:
    """Price regional constraints with an LP master and adopt indivisible offers.

    A fractional master point can allocate budgets for a fresh regional solve.
    Its weighted schedules are never returned as executable device commands.
    Coupling vectors use the shared row order and physical units in `upper`.
    Columns in the master are ordered first by region, then by offer.
    """

    def remaining_budget() -> float:
        return deadline - clock()

    offers: list[list[RegionalOffer]] = [[] for _ in range(count)]
    request = OfferRequest((0.0,) * len(upper))
    best: tuple[RegionalOffer, ...] = ()
    best_value = float("inf")
    for round_index in range(max_rounds):
        now = clock()
        if now >= deadline:
            break
        pending = tuple(index for index, rows in enumerate(offers) if not rows)
        active_regions = pending or tuple(range(count))
        # Reserve time for a pricing round even if every local solver needs
        # its whole allowance. Retry only missing initial offers before pricing.
        round_deadline = now + (deadline - now) / min(2, max_rounds - round_index)
        added = False
        for position, region in enumerate(active_regions):
            remaining = round_deadline - clock()
            if remaining <= 0:
                break
            try:
                offer = solve_region(region, request, remaining / (len(active_regions) - position))
            except IntervalNoSolution:
                continue
            _validate_offer(offer, len(upper))
            rows = offers[region]
            if not any(
                item.coupling == offer.coupling and item.objective == offer.objective
                for item in rows
            ):
                rows.append(offer)
                added = True
        if not all(offers):
            continue
        if all(len(rows) == 1 for rows in offers):
            initial = tuple(rows[0] for rows in offers)
            if _fits(initial, upper, tolerance):
                return initial
        if not added or remaining_budget() <= 0:
            break

        columns = tuple(offer for rows in offers for offer in rows)
        coupling = cast(
            _SparseMatrix,
            sparse.csr_matrix(np.array([offer.coupling for offer in columns], dtype=float).T),
        )
        membership = np.repeat(np.arange(count, dtype=np.intp), [len(rows) for rows in offers])
        balances = sparse.csr_matrix(
            (np.ones(len(columns)), (membership, np.arange(len(columns)))),
            shape=(count, len(columns)),
        )
        one_per_region = cast(_SparseMatrix, balances)
        costs = np.array([offer.objective for offer in columns], dtype=float)
        master = _price_master(costs, coupling, one_per_region, upper, remaining_budget)
        if master is None:
            break
        prices, allocation, phase_one = master

        if not phase_one:
            integer = _choose_whole(costs, coupling, one_per_region, upper, remaining_budget)
            if integer is not None:
                indices = np.flatnonzero(integer > 0.5)
                if np.array_equal(membership[indices], np.arange(count)):
                    selected = tuple(columns[i] for i in indices)
                    value = fsum(offer.objective for offer in selected)
                    if value < best_value and _fits(selected, upper, tolerance):
                        best, best_value = selected, value
            if float(costs @ allocation) < best_value:
                repaired = _resolve_allocation(
                    columns,
                    membership,
                    allocation,
                    upper,
                    count,
                    solve_region,
                    remaining_budget,
                    tolerance,
                )
                value = fsum(offer.objective for offer in repaired)
                if repaired and value < best_value:
                    best = repaired
                    best_value = value
        request = OfferRequest(prices, phase_one=phase_one)
    if not best:
        # A restricted pool cannot prove the full mixed-integer problem infeasible.
        raise IntervalNoSolution(
            "timelimit" if remaining_budget() <= 0 else "coordination_unresolved"
        )
    return best


def _validate_offer(offer: RegionalOffer, rows: int) -> None:
    if len(offer.coupling) != rows or not all(map(isfinite, (*offer.coupling, offer.objective))):
        raise ValueError("regional offer does not match the finite coupling axis")


def _fits(offers: tuple[RegionalOffer, ...], upper: tuple[float, ...], tolerance: float) -> bool:
    return all(
        fsum(values) <= bound + tolerance
        for values, bound in zip(
            zip(*(offer.coupling for offer in offers), strict=True), upper, strict=True
        )
    )


def _price_master(
    costs: _FloatArray,
    coupling: _SparseMatrix,
    membership: _SparseMatrix,
    upper: tuple[float, ...],
    remaining_budget: Callable[[], float],
) -> tuple[tuple[float, ...], _FloatArray, bool] | None:
    remaining = remaining_budget()
    if remaining <= 0:
        return None
    solve = cast(_SolveLinear, optimize.linprog)  # pyright: ignore[reportUnknownMemberType]
    result = solve(
        costs,
        A_ub=coupling,
        b_ub=upper,
        A_eq=membership,
        b_eq=np.ones(membership.shape[0]),
        method="highs",
        options={"time_limit": remaining},
    )
    if result.success and result.x is not None:
        return tuple(-float(x) for x in result.ineqlin.marginals), result.x, False
    remaining = remaining_budget()
    if result.status != 2 or remaining <= 0:
        return None
    horizontal = cast(_SparseStack, sparse.hstack)  # pyright: ignore[reportUnknownMemberType]
    slack = cast(Callable[[int], _SparseMatrix], sparse.eye)  # pyright: ignore[reportUnknownMemberType]
    zeros = cast(_SparseMatrix, sparse.csr_matrix((membership.shape[0], len(upper))))
    result = solve(
        np.r_[np.zeros(len(costs)), np.ones(len(upper))],
        A_ub=horizontal((coupling, -slack(len(upper))), format="csr"),
        b_ub=upper,
        A_eq=horizontal((membership, zeros), format="csr"),
        b_eq=np.ones(membership.shape[0]),
        method="highs",
        options={"time_limit": remaining},
    )
    if not result.success or result.x is None:
        return None
    return (
        tuple(-float(x) for x in result.ineqlin.marginals),
        result.x[: len(costs)],
        True,
    )


def _choose_whole(
    costs: _FloatArray,
    coupling: _SparseMatrix,
    membership: _SparseMatrix,
    upper: tuple[float, ...],
    remaining_budget: Callable[[], float],
) -> _FloatArray | None:
    remaining = remaining_budget()
    if remaining <= 0:
        return None
    count = membership.shape[0]
    solve = cast(_SolveInteger, optimize.milp)  # pyright: ignore[reportUnknownMemberType]
    vertical = cast(_SparseStack, sparse.vstack)  # pyright: ignore[reportUnknownMemberType]
    result = solve(
        costs,
        integrality=np.ones(len(costs), dtype=np.intp),
        bounds=optimize.Bounds(0, 1),
        constraints=optimize.LinearConstraint(
            vertical((membership, coupling), format="csr"),
            np.r_[np.ones(count), np.full(len(upper), -np.inf)],
            np.r_[np.ones(count), upper],
        ),
        options={"time_limit": remaining},
    )
    return result.x


def _resolve_allocation(
    columns: tuple[RegionalOffer, ...],
    membership: _IndexArray,
    allocation: _FloatArray,
    upper: tuple[float, ...],
    count: int,
    solve_region: Callable[[int, OfferRequest, float], RegionalOffer],
    remaining_budget: Callable[[], float],
    tolerance: float,
) -> tuple[RegionalOffer, ...]:
    contributions = np.array([offer.coupling for offer in columns]) * allocation[:, None]
    slack_share = (np.array(upper) - contributions.sum(axis=0)) / count
    repaired: list[RegionalOffer] = []
    for region in range(count):
        remaining = remaining_budget()
        if remaining <= 0:
            return ()
        budget = tuple(
            float(x) for x in contributions[membership == region].sum(axis=0) + slack_share
        )
        try:
            offer = solve_region(
                region,
                OfferRequest((0.0,) * len(upper), budget),
                remaining / (count - region),
            )
        except IntervalNoSolution:
            return ()
        _validate_offer(offer, len(upper))
        repaired.append(offer)
    selected = tuple(repaired)
    return selected if _fits(selected, upper, tolerance) else ()
