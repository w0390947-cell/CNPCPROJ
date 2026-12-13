"""Linearize the floating radial AC point calculation for dispatch proposals."""

from .application_envelope import radial_point_observation
from .contracts_envelope import ACDispatchLinearization, RadialEnvelope


def linearize_ac_dispatch(
    network: RadialEnvelope,
    p_mw: tuple[float, ...],
    q_mvar: tuple[float, ...],
    injection_buses: tuple[str, ...],
    *,
    increment_mva: float,
) -> ACDispatchLinearization:
    """Differentiate demand at the named buses. Engineering checks are separate."""
    if not 0 < increment_mva < float("inf"):
        raise ValueError("AC linearization requires a positive finite increment")
    locations = tuple(network.buses.index(bus) for bus in injection_buses)
    if len(set(locations)) != len(locations):
        raise ValueError("AC linearization buses must be unique")

    def observe(p: tuple[float, ...], q: tuple[float, ...]) -> tuple[float, ...]:
        result = radial_point_observation(network, p, q, branch_powers=True)
        return (
            result.pcc_p_mw,
            result.pcc_q_mvar,
            *result.voltage_pu,
            *result.sending_p_mw,
            *result.sending_q_mvar,
            *result.receiving_p_mw,
            *result.receiving_q_mvar,
        )

    center = observe(p_mw, q_mvar)

    def delta(values: tuple[float, ...]) -> tuple[float, ...]:
        return tuple((x - y) / increment_mva for x, y in zip(values, center, strict=True))

    active: list[tuple[float, ...]] = []
    reactive: list[tuple[float, ...]] = []
    for location in locations:
        p, q = list(p_mw), list(q_mvar)
        p[location] += increment_mva
        q[location] += increment_mva
        active.append(delta(observe(tuple(p), q_mvar)))
        reactive.append(delta(observe(p_mw, tuple(q))))
    return ACDispatchLinearization(center, tuple(active), tuple(reactive))
