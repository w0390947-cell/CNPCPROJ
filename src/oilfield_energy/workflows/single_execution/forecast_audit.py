"""Independent forecast purchasing and incomer-direction check of a finite backup."""

from dataclasses import dataclass
from fractions import Fraction
from math import inf

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.contracts import ACPathCertificate, PowerInterval
from oilfield_energy.modules.resources.contracts import DeviceBox

from .contracts_unified import UnifiedDomain
from .finite_backup import certify_finite_minute
from .network import finite_receiving_power_lower


@dataclass(frozen=True)
class ForecastReceivingAssessment:
    """Per-line forecast evidence with one-based minute numbers."""

    branch_index: int
    minimum_receiving_mw: float
    unproven_minutes: int
    first_unproven_minute: int | None
    unproven_minute_bounds_mw: tuple[tuple[int, float], ...] = ()


@dataclass(frozen=True)
class FiniteForecastAudit:
    minutes: int
    purchase_mwh: PowerInterval
    receiving: tuple[ForecastReceivingAssessment, ...]


def audit_finite_forecast(
    domain: UnifiedDomain, initial: DeviceBox, branches: tuple[int, ...]
) -> FiniteForecastAudit:
    backup = domain.finite_backup
    if backup is None or len(backup.commands) != len(domain.forecasts):
        raise ValueError("forecast audit requires a complete finite backup")
    if len(set(branches)) != len(branches) or any(
        not 0 <= index < len(domain.network.branches) for index in branches
    ):
        raise ValueError("forecast audit requires unique, in-service branch indices")

    box = initial
    minimum = [inf] * len(branches)
    unproven: list[list[tuple[int, float]]] = [[] for _ in branches]
    purchase_low = purchase_high = Fraction(0)
    storage = tuple(resource.kind == "storage" for resource in domain.devices.resources)
    for step, command in enumerate(backup.commands):
        prior = box
        _, box, proof = certify_finite_minute(domain, backup, box, step, command, storage, False)
        if branches:
            bounds = finite_receiving_power_lower(domain, step, prior, box, proof)
            for i, branch in enumerate(branches):
                bound = bounds[branch]
                minimum[i] = min(minimum[i], bound)
                if bound < 0:
                    unproven[i].append((step + 1, bound))
        intervals = (
            (
                (
                    Fraction(segment.end_fraction) - Fraction(segment.start_fraction),
                    segment.enclosure.pcc_p_mw,
                )
                for segment in proof.segments
            )
            if isinstance(proof, ACPathCertificate)
            else ((Fraction(1), proof.pcc_p_mw),)
        )
        for fraction, pcc in intervals:
            if pcc is None:
                raise ValueError("forecast audit requires a certified PCC purchase interval")
            purchase_low += fraction * max(Fraction(0), Fraction(pcc.low))
            purchase_high += fraction * max(Fraction(0), Fraction(pcc.high))
    return FiniteForecastAudit(
        minutes=len(backup.commands),
        purchase_mwh=PowerInterval(low=lower(purchase_low / 60), high=upper(purchase_high / 60)),
        receiving=tuple(
            ForecastReceivingAssessment(
                branch, smallest, len(minutes), minutes[0][0] if minutes else None, tuple(minutes)
            )
            for branch, smallest, minutes in zip(branches, minimum, unproven, strict=True)
        ),
    )
