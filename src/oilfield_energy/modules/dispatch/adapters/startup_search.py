"""Bounded SLSQP proposal for continuous startup P/Q controls."""

from collections.abc import Callable, Sequence
from typing import Protocol, cast

import numpy as np
from numpy.typing import NDArray
from scipy import optimize  # pyright: ignore[reportMissingTypeStubs]

Vector = NDArray[np.float64]


class _SearchResult(Protocol):
    x: Vector
    message: str


class _Minimize(Protocol):
    def __call__(
        self,
        objective: Callable[[Vector], float],
        seed: list[float],
        *,
        method: str,
        bounds: list[tuple[float | None, float]],
        constraints: list[dict[str, str | Callable[[Vector], Vector]]],
        options: dict[str, int | float],
    ) -> _SearchResult: ...


def search_startup_point(
    seed: Vector,
    bounds: Sequence[tuple[float, float]],
    margins: Callable[[Vector], Vector],
) -> tuple[Vector, str, dict[str, float]]:
    # Maximize the minimum normalized planning margin. A negative slack allows
    # an infeasible starting guess; a zero slack permits boundary solutions.
    settings = {"max_iterations": 100, "ftol": 1e-10, "normalized_slack_cap": 1e-4}
    minimize = cast(_Minimize, optimize.minimize)  # pyright: ignore[reportUnknownMemberType]
    result = minimize(
        lambda x: -x[-1],
        [*seed, 0.0],
        method="SLSQP",
        bounds=[*bounds, (None, settings["normalized_slack_cap"])],
        constraints=[{"type": "ineq", "fun": lambda x: margins(x[:-1]) - x[-1]}],
        options={"maxiter": settings["max_iterations"], "ftol": settings["ftol"]},
    )
    return result.x[:-1], str(result.message), settings
