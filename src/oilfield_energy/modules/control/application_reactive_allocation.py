"""Allocate aggregate reactive targets within explicit resource envelopes."""

from collections.abc import Iterable, Mapping
from math import isfinite

from ..resources.contracts import ReactiveCapability
from .contracts import ReactiveAllocation

_TOLERANCE = 1e-9


def allocate_bounded_reactive_power(
    requested_total_mvar: float,
    base_targets_mvar: Mapping[str, float],
    capabilities: Iterable[ReactiveCapability],
) -> ReactiveAllocation:
    """Move from per-resource base targets to an aggregate target.

    The base plan is clipped to the current physical envelope first. Remaining
    movement is distributed in proportion to same-cycle headroom. A residual
    is returned explicitly when the requested total is outside the envelope.
    """

    requested = float(requested_total_mvar)
    if not isfinite(requested):
        raise ValueError("requested_total_mvar must be finite")
    capabilities = tuple(capabilities)
    if not capabilities:
        return ReactiveAllocation(requested, 0.0, requested, ())
    ids = [item.resource_id for item in capabilities]
    if len(set(ids)) != len(ids):
        raise ValueError("reactive capability resource ids must be unique")
    if set(base_targets_mvar) != set(ids):
        raise ValueError("base targets must cover every reactive capability exactly")

    lower = [item.minimum_mvar for item in capabilities]
    upper = [item.maximum_mvar for item in capabilities]
    targets: list[float] = []
    for index, resource_id in enumerate(ids):
        value = float(base_targets_mvar[resource_id])
        if not isfinite(value):
            raise ValueError("reactive base targets must be finite")
        targets.append(min(upper[index], max(lower[index], value)))

    delta = requested - sum(targets)
    if delta > _TOLERANCE:
        headroom = [max(0.0, upper[i] - targets[i]) for i in range(len(ids))]
        available = sum(headroom)
        movement = min(delta, available)
        if available > _TOLERANCE:
            for index, room in enumerate(headroom):
                targets[index] += movement * room / available
    elif delta < -_TOLERANCE:
        headroom = [max(0.0, targets[i] - lower[i]) for i in range(len(ids))]
        available = sum(headroom)
        movement = min(-delta, available)
        if available > _TOLERANCE:
            for index, room in enumerate(headroom):
                targets[index] -= movement * room / available

    achieved = float(sum(targets))
    residual = requested - achieved
    if abs(residual) <= _TOLERANCE:
        residual = 0.0
    return ReactiveAllocation(
        requested_total_mvar=requested,
        achieved_total_mvar=achieved,
        unserved_mvar=residual,
        targets_mvar=tuple(zip(ids, targets, strict=True)),
    )
