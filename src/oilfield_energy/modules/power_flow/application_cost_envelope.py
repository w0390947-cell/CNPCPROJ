"""AC power enclosures for costing, without granting engineering-limit safety."""

from .application_envelope import certify_ac_box
from .contracts_envelope import ACPowerEnclosure, PowerInterval, RadialEnvelope


def enclose_ac_power(
    network: RadialEnvelope,
    p_mw: tuple[PowerInterval, ...],
    q_mvar: tuple[PowerInterval, ...],
) -> ACPowerEnclosure:
    # Engineering rejection occurs only AFTER the self-map/uniqueness proof.
    # Its complete bounds remain mathematical evidence; never interpret the
    # absence of engineering certification as absence of a power enclosure.
    certificate = certify_ac_box(network, p_mw, q_mvar)
    floor = network.voltage_min_pu
    if certificate.voltage_bounds:
        enclosed_floor = min(v.low for v in certificate.voltage_bounds)
        if 0 < enclosed_floor < floor:
            # Uniqueness must apply to the actual enclosed voltage domain,
            # including an interior voltage below the engineering lower limit.
            # Re-evaluate exact inequalities at that outward-rounded floor.
            floor = enclosed_floor
            certificate = certify_ac_box(
                network.model_copy(update={"voltage_min_pu": floor}), p_mw, q_mvar
            )
    if (
        not certificate.voltage_bounds
        or min(v.low for v in certificate.voltage_bounds) < floor
        or certificate.contraction_upper is None
        or not 0 <= certificate.contraction_upper < 1
        or certificate.high_voltage_uniqueness_upper is None
        or not 0 <= certificate.high_voltage_uniqueness_upper < 1
        or certificate.pcc_p_mw is None
        or certificate.pcc_q_mvar is None
    ):
        return ACPowerEnclosure(enclosed=False, reason=certificate.reason)
    return ACPowerEnclosure(
        enclosed=True,
        voltage_floor_pu=floor,
        contraction_upper=certificate.contraction_upper,
        high_voltage_uniqueness_upper=certificate.high_voltage_uniqueness_upper,
        pcc_p_mw=certificate.pcc_p_mw,
        pcc_q_mvar=certificate.pcc_q_mvar,
    )
