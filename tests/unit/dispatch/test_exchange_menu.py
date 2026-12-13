"""Signed, indivisible regional exchanges with independent brute force checks."""

import random
from itertools import product
from math import inf, nan

import pytest

from oilfield_energy.modules.dispatch.highs import select_exchange_options


def _cost(menus, request, row):
    points = [m[j] for m, j in zip(menus, row, strict=True)]
    return sum(
        abs(sum(axis) - t)
        for axis, t in zip(zip(*points, strict=True), request, strict=True)
    ) + (1e-4 * sum(p * p + q * q for p, q in points))


def test_signed_selection_matches_enumeration():
    rng = random.Random(806)
    for case in range(200):
        menus = tuple(
            ((0.0, 0.0),)
            + tuple(
                (rng.uniform(-2, 2), rng.uniform(-2, 2))
                for _ in range(rng.randrange(4))
            )
            for _ in range(1 + case % 7)
        )
        request = rng.uniform(-2, 2), rng.uniform(-2, 2)
        rows = list(product(*(range(len(m)) for m in menus)))
        denied = tuple(rng.sample(rows, min(len(rows), case % 6)))
        chosen = select_exchange_options(menus, request, denied)
        zero = sum(map(abs, request))
        expected = min(
            [zero] + [_cost(menus, request, r) for r in rows if r not in denied]
        )
        actual = zero if chosen is None else _cost(menus, request, chosen)
        assert chosen not in denied
        assert actual == pytest.approx(expected, rel=0, abs=1e-12)


def test_regional_exclusion_preserves_original_indices_and_combination_bans():
    menus = (((0.0, 0.0), (-0.1, 0.1), (-0.06, 0.06)), ((0.0, 0.0), (-0.04, 0.04)))
    request = (-0.1, 0.1)
    assert select_exchange_options(menus, request, (), ((0, 1),)) == (2, 1)
    assert select_exchange_options(menus, request, ((2, 1),), ((0, 1),)) == (2, 0)
    assert select_exchange_options(menus, (0.0, 0.0)) is None
    assert select_exchange_options(menus, (0.1, -0.1)) is None


def test_large_table_uses_milp_with_same_signs():
    menus = (((0.0, 0.0), (0.125, -0.25)),) * 32
    choice = select_exchange_options(menus, (1.0, -2.0), (), ((0, 1),))
    assert choice is not None and choice[0] == 0 and sum(choice) == 8


@pytest.mark.parametrize("bad", [inf, nan, -inf])
def test_malformed_options_are_rejected(bad):
    with pytest.raises(ValueError):
        select_exchange_options((((0.0, 0.0), (bad, 1.0)),), (1.0, 0.0))
    with pytest.raises(ValueError):
        select_exchange_options((((0.0, 0.0),),), (0.0, bad))
    with pytest.raises(ValueError):
        select_exchange_options((((0.0, 0.0),),), (0.0, 1.0), (), ((0, 0),))
