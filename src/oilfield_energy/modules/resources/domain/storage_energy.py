"""Resource-owned signed linear-power integrals and interior energy extrema."""

from fractions import Fraction as F

from ..contracts import EnergyModel


def linear_power_means(a: F, b: F) -> tuple[F, F]:
    """Mean discharge and charge power, separately, on a linear segment."""
    if a >= 0 and b >= 0:
        return (a + b) / 2, F(0)
    if a <= 0 and b <= 0:
        return F(0), -(a + b) / 2
    positive, negative = max(a, b), -min(a, b)
    return positive**2 / (2 * (positive + negative)), negative**2 / (2 * (positive + negative))


def linear_storage_energy(a: F, b: F, model: EnergyModel) -> F:
    """Integral of efficiency-adjusted power along the linear endpoint segment."""
    discharge, charge = linear_power_means(a, b)
    return (
        F(model.step_minutes)
        / 60
        * (charge * F(model.eta_charge) - discharge / F(model.eta_discharge))
    )


def linear_storage_extrema(a: F, b: F, model: EnergyModel) -> tuple[F, F]:
    """Energy changes at both boundaries and the interior zero crossing."""
    changes = [F(0), linear_storage_energy(a, b, model)]
    if a * b < 0:
        changes.append(linear_storage_energy(a, F(0), model) * (-a / (b - a)))
    return min(changes), max(changes)
