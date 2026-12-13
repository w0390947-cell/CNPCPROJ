"""Bounded signed exchange selection for small fleets of discrete offers."""

from itertools import product
from math import fsum, isfinite

import numpy as np
from scipy.spatial import cKDTree

Pair = tuple[float, float]
Menus = tuple[tuple[Pair, ...], ...]


def _side(menus: Menus, axes: list[int]) -> tuple[list[tuple[int, ...]], np.ndarray]:
    choices = list(product(*(range(len(menus[i])) for i in axes)))
    data = np.zeros((len(choices), 3))
    for column, i in enumerate(axes):
        pq = np.asarray(menus[i], dtype=float)[[row[column] for row in choices]]
        data[:, :2] += pq
        data[:, 2] += 1e-4 * (pq * pq).sum(axis=1)
    return choices, data


def select_exchange(
    menus: Menus,
    request: Pair,
    excluded: tuple[tuple[int, ...], ...] = (),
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
    groups: list[list[int]] = [[], []]
    sizes = [1, 1]
    for i in sorted(range(len(menus)), key=lambda j: -len(menus[j])):
        side = int(sizes[0] > sizes[1])
        sizes[side] *= len(menus[i])
        groups[side].append(i)
    denied = set(excluded)
    k = min(len(denied) + 1, sizes[1])
    if max(sizes) > 32768 or k * sizes[0] > 262144:
        raise OverflowError("exchange table exceeds bounded query, use MILP")
    a, x = _side(menus, groups[0])
    b, y = _side(menus, groups[1])
    distance, index = cKDTree(y).query(
        (*request, 0.0) - x, k=list(range(1, k + 1)), p=1, eps=0.0
    )
    best = fsum(map(abs, request))
    selected = None
    order = np.argsort(groups[0] + groups[1]).tolist()
    for i in range(len(a)):
        for weight, j in zip(distance[i], index[i], strict=True):
            if weight >= best:
                break
            halves = a[i] + b[j]
            candidate = tuple(halves[pos] for pos in order)
            if candidate not in denied:
                best, selected = weight, candidate
                break
    return selected
