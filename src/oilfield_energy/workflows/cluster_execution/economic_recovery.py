"""Recover separately admissible regional channels of a rejected cost proposal."""

from collections.abc import Callable
from math import fsum
from typing import Literal

from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective
from oilfield_energy.modules.power_flow.contracts import NetworkEnvelopeFailure
from oilfield_energy.modules.resources.contracts import TubeCommand

from .contracts_safety import ClusterContinuation, ClusterSafetyDomain

ScaleRejectedEconomic = bool | Literal["regional_cost"] | ClusterIntervalObjective
_STEP_FRACTIONS = (1.0, 0.5, 0.25, 0.125)


def recover_import_headroom(
    domain: ClusterSafetyDomain, minute: int, failure: ValueError,
    retained: tuple[TubeCommand, ...], proposal: tuple[TubeCommand, ...],
    certify: Callable[[tuple[TubeCommand, ...]], ClusterContinuation],
) -> ClusterContinuation | None:
    """Reduce incremental PCS demand on a binding joint import transition."""
    if (
        not isinstance(failure, NetworkEnvelopeFailure) or failure.region is not None
        or failure.p is None or failure.minute not in (minute, minute + 1)
    ):
        return None
    excess = failure.p.high - domain.import_limit_mw
    if excess <= 0:
        return None
    changes = tuple(
        tuple(
            max(0.0, old - target) if device.kind == "storage" else 0.0
            for device, old, target in zip(region.devices.resources, base.p_mw, goal.p_mw, strict=True)
        )
        for region, base, goal in zip(domain.regions, retained, proposal, strict=True)
    )
    demand = fsum(
        device.alpha_p * delta
        for region, row in zip(domain.regions, changes, strict=True)
        for device, delta in zip(region.devices.resources, row, strict=True)
    )
    if demand <= 0:
        return None
    # This ratio ignores losses. Only a fully repeated joint proof can admit it.
    for fraction in dict.fromkeys((min(1.0, excess / demand), 0.5, 1.0)):
        trial = tuple(
            goal.model_copy(update={"p_mw": tuple(
                target + fraction * delta for target, delta in zip(goal.p_mw, row, strict=True)
            )})
            for goal, row in zip(proposal, changes, strict=True)
        )
        if trial not in (retained, proposal):
            try:
                return certify(trial)
            except ValueError:
                pass
    return None


def recover_regional_cost_channels(
    domain: ClusterSafetyDomain,
    retained: tuple[TubeCommand, ...],
    proposal: tuple[TubeCommand, ...],
    certify: Callable[[tuple[TubeCommand, ...]], ClusterContinuation],
) -> ClusterContinuation | None:
    """Keep storage P and recertify the combined continuation after each change."""
    renewable_increase = tuple(
        tuple(
            max(0.0, target - old) if device.kind in ("wind", "pv") else 0.0
            for device, old, target in zip(
                region.devices.resources, base.p_mw, goal.p_mw, strict=True
            )
        )
        for region, base, goal in zip(domain.regions, retained, proposal, strict=True)
    )
    reactive_change = tuple(
        tuple(
            target - old for old, target in zip(base.q_mvar, goal.q_mvar, strict=True)
        )
        for base, goal in zip(retained, proposal, strict=True)
    )
    active_order = sorted(
        range(len(retained)), key=lambda i: fsum(renewable_increase[i]), reverse=True
    )
    selected = list(retained)
    proof: ClusterContinuation | None = None
    for axis, changes, order in (
        ("p_mw", renewable_increase, active_order),
        ("q_mvar", reactive_change, range(len(retained))),
    ):
        for i in order:
            if not any(changes[i]):
                continue
            base = selected[i]
            values = base.p_mw if axis == "p_mw" else base.q_mvar
            for fraction in _STEP_FRACTIONS:
                adjusted = tuple(
                    old + fraction * delta
                    for old, delta in zip(values, changes[i], strict=True)
                )
                if adjusted == values:
                    continue
                command = base.model_copy(update={axis: adjusted})
                trial = (*selected[:i], command, *selected[i + 1 :])
                try:
                    accepted = certify(trial)
                except ValueError:
                    continue
                selected[i], proof = command, accepted
                break
    return proof
