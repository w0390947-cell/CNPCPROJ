"""Bounded signed exchange selection for small fleets of discrete offers."""

from collections.abc import Callable
from itertools import product
from math import fsum, isfinite
from typing import Protocol, cast

import numpy as np
from numpy.typing import NDArray
from scipy import spatial  # pyright: ignore[reportMissingTypeStubs]

from .highs_model import HighsLinearModel

Pair = tuple[float, float]
Menus = tuple[tuple[Pair, ...], ...]


class _Index(Protocol):
    def query(
        self, points: NDArray[np.float64], *, k: list[int], p: int, eps: float
    ) -> tuple[NDArray[np.float64], NDArray[np.intp]]: ...


def _side(
    menus: Menus, axes: list[int]
) -> tuple[list[tuple[int, ...]], NDArray[np.float64]]:
    choices = list(product(*(range(len(menus[i])) for i in axes)))
    data = np.zeros((len(choices), 3))
    for column, i in enumerate(axes):
        pq = np.asarray(menus[i], dtype=float)[[row[column] for row in choices]]
        data[:, :2] += pq
        data[:, 2] += 1e-4 * (pq * pq).sum(axis=1)
    return choices, data


def select_exchange_options(
    menus: Menus,
    request: Pair,
    excluded: tuple[tuple[int, ...], ...] = (),
    excluded_options: tuple[tuple[int, int], ...] = (),
) -> tuple[int, ...] | None:
    """Minimize L1 shortfall plus separable movement cost, before physical admission.

    Index half the regions and query with the residual from the other half.
    The third coordinate adds both nonnegative movement costs to the L1 distance.
    A denied tuple can suppress at most one neighbor for a fixed left half.
    """
    if (
        not menus
        or any(not m or m[0] != (0.0, 0.0) for m in menus)
        or not all(map(isfinite, request))
        or not all(isfinite(p) and isfinite(q) for m in menus for p, q in m)
    ):
        raise ValueError("finite signed offers and a zero fallback per region required")
    if any(
        len(row) != len(menus)
        or any(j < 0 or j >= len(m) for m, j in zip(menus, row, strict=True))
        for row in excluded
    ):
        raise ValueError("invalid excluded bundle")
    if request == (0.0, 0.0):
        return None
    if any(
        not 0 <= i < len(menus) or not 0 < j < len(menus[i])
        for i, j in excluded_options
    ):
        raise ValueError("invalid regional exclusion or excluded fallback")
    blocked = set(excluded_options)
    positions = tuple(
        tuple(j for j in range(len(m)) if (i, j) not in blocked)
        for i, m in enumerate(menus)
    )
    reduced = tuple(
        tuple(m[j] for j in idx) for m, idx in zip(menus, positions, strict=True)
    )
    denied = {
        tuple(idx.index(j) for idx, j in zip(positions, row, strict=True))
        for row in excluded
        if all((i, j) not in blocked for i, j in enumerate(row))
    }
    selected = _select(reduced, request, denied)
    if selected is None:
        return None
    return tuple(idx[j] for idx, j in zip(positions, selected, strict=True))


def _select(
    menus: Menus, request: Pair, denied: set[tuple[int, ...]]
) -> tuple[int, ...] | None:
    groups: list[list[int]] = [[], []]
    sizes = [1, 1]
    for i in sorted(range(len(menus)), key=lambda j: -len(menus[j])):
        side = int(sizes[0] > sizes[1])
        sizes[side] *= len(menus[i])
        groups[side].append(i)
    k = min(len(denied) + 1, sizes[1])
    if max(sizes) > 32768 or k * sizes[0] > 262144:
        return _milp(menus, request, denied)
    a, x = _side(menus, groups[0])
    b, y = _side(menus, groups[1])
    # SciPy exports this extension type without a Python signature.
    factory = cast(Callable[[NDArray[np.float64]], _Index], spatial.cKDTree)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    tree = factory(y)
    distance, index = tree.query(
        np.asarray((*request, 0.0)) - x, k=list(range(1, k + 1)), p=1, eps=0.0
    )
    best = fsum(map(abs, request))
    selected = None
    axes = groups[0] + groups[1]
    order = sorted(range(len(axes)), key=axes.__getitem__)
    for i in range(len(a)):
        for neighbor in range(k):
            weight, j = float(distance[i, neighbor]), int(index[i, neighbor])
            if weight >= best:
                break
            halves = a[i] + b[j]
            candidate = tuple(halves[pos] for pos in order)
            if candidate not in denied:
                best, selected = weight, candidate
                break
    return selected


def _milp(
    menus: Menus, request: Pair, denied: set[tuple[int, ...]]
) -> tuple[int, ...] | None:
    model = HighsLinearModel()
    groups: list[list[int]] = []
    for i, menu in enumerate(menus):
        group = [
            model.var(
                f"exchange_{i}_{j}",
                0,
                1,
                objective=1e-4 * (p * p + q * q),
                integer=True,
            )
            for j, (p, q) in enumerate(menu)
        ]
        model.constraint(dict.fromkeys(group, 1.0), lb=1.0, ub=1.0)
        groups.append(group)
    for axis, target in enumerate(request):
        terms = {
            v: option[axis]
            for group, menu in zip(groups, menus, strict=True)
            for v, option in zip(group, menu, strict=True)
        }
        terms[model.var(f"under_{axis}", lb=0, objective=1)] = 1.0
        terms[model.var(f"over_{axis}", lb=0, objective=1)] = -1.0
        model.constraint(terms, lb=target, ub=target)
    for row in sorted(denied):
        model.constraint(
            {group[j]: 1.0 for group, j in zip(groups, row, strict=True)},
            ub=len(groups) - 1,
        )
    result = model.solve(time_limit_seconds=1.0)
    if result.status not in (0, 1) or result.x is None:
        return None
    # An incumbent at the time limit is a proposal only. Recompute its full
    # objective and check every discrete constraint independently of slacks.
    values = result.x
    chosen: list[int] = []
    for group in groups:
        row = [float(values[v]) for v in group]
        if any(not isfinite(x) or min(abs(x), abs(x - 1)) > 1e-6 for x in row):
            return None
        indices = [j for j, x in enumerate(row) if x > 0.5]
        if len(indices) != 1:
            return None
        chosen.append(indices[0])
    selected = tuple(chosen)
    points = [m[j] for m, j in zip(menus, selected, strict=True)]
    cost = fsum(abs(t - fsum(v[k] for v in points)) for k, t in enumerate(request))
    cost += 1e-4 * fsum(p * p + q * q for p, q in points)
    return (
        selected if selected not in denied and cost < fsum(map(abs, request)) else None
    )
