# pyright: strict
"""Paired run-level statistics; minutes and task directions are not replicates."""

from math import isfinite, sqrt
from random import Random
from statistics import mean, NormalDist


def binary_rate_interval(passed: int, total: int) -> tuple[float, float] | None:
    """Two-sided 95% Wilson interval for independent run-level indicators."""
    if not 0 <= passed <= total:
        raise ValueError("invalid binomial counts")
    if not total:
        return None
    fraction = passed / total
    z = NormalDist().inv_cdf(0.975)
    center = (fraction + z * z / (2 * total)) / (1 + z * z / total)
    radius = (
        z
        * sqrt(fraction * (1 - fraction) / total + z * z / (4 * total * total))
        / (1 + z * z / total)
    )
    return max(0.0, center - radius), min(1.0, center + radius)


def paired_mean_interval(
    left: tuple[float, ...], right: tuple[float, ...], *, seed: int, draws: int = 10000
) -> tuple[float, float, float]:
    if (
        not left
        or len(left) != len(right)
        or draws < 100
        or any(not isfinite(x) for x in (*left, *right))
    ):
        raise ValueError("paired finite complete-run observations required")
    delta = tuple(a - b for a, b in zip(left, right, strict=True))
    rng = Random(seed)
    samples = sorted(
        mean(delta[rng.randrange(len(delta))] for _ in delta) for _ in range(draws)
    )
    return (
        mean(delta),
        samples[int(0.025 * draws)],
        samples[min(draws - 1, int(0.975 * draws))],
    )


def zero_failure_upper_bound(independent_runs: int, confidence: float = 0.95) -> float:
    """Exact one-sided binomial upper bound, conditional on the sampling law."""
    if independent_runs < 1 or not 0 < confidence < 1:
        raise ValueError("invalid independent-run count or confidence")
    return 1 - (1 - confidence) ** (1 / independent_runs)
