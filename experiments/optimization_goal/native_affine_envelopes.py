"""Reduce sampled upper limits for an affine minute trajectory."""

from collections.abc import Iterable
from fractions import Fraction


def affine_upper_limit_vertices(samples: Iterable[float]) -> tuple[tuple[int, float], ...]:
    """Return the indices that constrain every affine path below the sample grid."""
    vertices: list[tuple[int, Fraction]] = []
    values = tuple(samples)
    if not values:
        raise ValueError("an affine limit requires at least one sample")
    for index, value in enumerate(values):
        next_value = Fraction(value)
        while len(vertices) > 1:
            (i, first), (j, middle) = vertices[-2:]
            if (middle - first) * (index - j) < (next_value - middle) * (j - i):
                break
            vertices.pop()
        vertices.append((index, next_value))
    return tuple((index, values[index]) for index, _ in vertices)
