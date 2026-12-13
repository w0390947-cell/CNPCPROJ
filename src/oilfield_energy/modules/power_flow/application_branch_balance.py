"""Power bounds at line terminals from radial energy balance."""

from fractions import Fraction

from oilfield_energy.kernel.enclosures import lower, upper

from .application_loss_envelope import ac_loss_coefficients
from .contracts_envelope import (
    ACBoxCertificate,
    BranchReactivePowerBounds,
    PowerInterval,
    RadialEnvelope,
)


def downstream_buses(network: RadialEnvelope) -> tuple[tuple[int, ...], ...]:
    """Return each radial branch's receiving subtree in branch order."""
    downstream = [[i] for i in range(len(network.buses))]
    for branch in reversed(network.branches):
        downstream[branch.parent].extend(downstream[branch.child])
    return tuple(tuple(downstream[branch.child]) for branch in network.branches)


def receiving_active_lower_bounds(
    network: RadialEnvelope,
    initial_p_mw: tuple[PowerInterval, ...],
    final_p_mw: tuple[PowerInterval, ...],
    branch_current_pu_bounds: tuple[PowerInterval, ...] = (),
    *,
    parent_terminals: tuple[int, ...] = (),
) -> tuple[float, ...]:
    """Bound station imports along an affine path, at the child unless explicitly selected.

    The input currents, when supplied, must enclose the same physical path.
    A selected line's own loss belongs to its sending end. Only downstream
    losses contribute to its receiving power. The network has reactive shunts.
    """
    child = _terminal_import_lower_bounds(
        network, initial_p_mw, final_p_mw, branch_current_pu_bounds, at_parent=False
    )
    if not parent_terminals:
        return child
    if len(set(parent_terminals)) != len(parent_terminals) or any(
        not 0 <= i < len(network.branches) for i in parent_terminals
    ):
        raise ValueError("parent terminals must name distinct in-service branches")
    parent = parent_terminal_import_lower_bounds(network, initial_p_mw, final_p_mw, branch_current_pu_bounds)
    return tuple(parent[i] if i in parent_terminals else value for i, value in enumerate(child))


def parent_terminal_import_lower_bounds(
    network: RadialEnvelope,
    initial_p_mw: tuple[PowerInterval, ...],
    final_p_mw: tuple[PowerInterval, ...],
    branch_current_pu_bounds: tuple[PowerInterval, ...],
) -> tuple[float, ...]:
    """Bound child-to-parent import at the parent, including the selected line's loss."""
    return _terminal_import_lower_bounds(
        network, initial_p_mw, final_p_mw, branch_current_pu_bounds, at_parent=True
    )


def downstream_active_loss_lower_bounds(
    network: RadialEnvelope,
    net_p_lower_mw: tuple[Fraction, ...],
    net_q_lower_mvar: tuple[Fraction, ...],
) -> tuple[float, ...]:
    """Bound downstream MW losses for feasible voltages and bounded nodal demand.

    Inputs exclude grid shunts and must cover every candidate over the same
    interval. Results follow branch order and exclude each branch's own loss.
    This conditional balance bound does not certify AC feasibility.
    """
    if len(net_p_lower_mw) != len(network.buses) or len(net_q_lower_mvar) != len(network.buses):
        raise ValueError("downstream loss bounds require matching nodal demand axes")
    base, series, shunts = ac_loss_coefficients(network)
    min_v2 = Fraction(network.voltage_min_pu) ** 2
    max_v2 = Fraction(network.voltage_max_pu) ** 2
    denominator = base**2 * max_v2
    active = list(net_p_lower_mw)
    reactive = list(net_q_lower_mvar)
    losses = [Fraction(0)] * len(network.buses)
    results = [0.0] * len(network.branches)
    for bus, coefficient in shunts:
        reactive[bus] += coefficient * (min_v2 if coefficient >= 0 else max_v2)
    for index in reversed(range(len(network.branches))):
        edge = network.branches[index]
        parent, child = edge.parent, edge.child
        current_squared = (max(0, active[child]) ** 2 + max(0, reactive[child]) ** 2) / denominator
        r, x = series[index]
        own = r * current_squared
        active[parent] += active[child] + own
        reactive[parent] += reactive[child] + x * current_squared
        results[index] = lower(losses[child])
        losses[parent] += losses[child] + own
    return tuple(results)


def branch_reactive_power_bounds(
    network: RadialEnvelope,
    initial_q_mvar: tuple[PowerInterval, ...],
    final_q_mvar: tuple[PowerInterval, ...],
    certificate: ACBoxCertificate,
) -> BranchReactivePowerBounds:
    """Enclose both branch terminals on the path covered by the AC certificate.

    Demand includes external load less device injection, but excludes network
    shunts. The receiving terminal contains subtree demand and downstream
    series losses. The sending terminal includes the selected branch loss.
    """
    if (
        not certificate.certified
        or len(initial_q_mvar) != len(network.buses)
        or len(final_q_mvar) != len(network.buses)
        or len(certificate.voltage_bounds) != len(network.buses)
        or any(voltage.low <= 0 for voltage in certificate.voltage_bounds)
        or len(certificate.branch_current_pu_bounds) != len(network.branches)
        or any(current.low < 0 for current in certificate.branch_current_pu_bounds)
    ):
        raise ValueError(
            "reactive branch balance requires matching certified demand, voltage and current axes"
        )
    _, series, shunts = ac_loss_coefficients(network)
    first_low = [Fraction(row.low) for row in initial_q_mvar]
    first_high = [Fraction(row.high) for row in initial_q_mvar]
    last_low = [Fraction(row.low) for row in final_q_mvar]
    last_high = [Fraction(row.high) for row in final_q_mvar]
    correction_low = [Fraction(0)] * len(network.buses)
    correction_high = correction_low.copy()
    for bus, coefficient in shunts:
        voltage = certificate.voltage_bounds[bus]
        a, b = coefficient * Fraction(voltage.low) ** 2, coefficient * Fraction(voltage.high) ** 2
        correction_low[bus], correction_high[bus] = min(a, b), max(a, b)

    receiving: list[PowerInterval] = []
    sending: list[PowerInterval] = []
    for index in reversed(range(len(network.branches))):
        edge = network.branches[index]
        parent, child = edge.parent, edge.child
        current = certificate.branch_current_pu_bounds[index]
        coefficient = series[index][1]
        own_low = coefficient * Fraction(current.low) ** 2
        own_high = coefficient * Fraction(current.high) ** 2
        lo = min(first_low[child], last_low[child]) + correction_low[child]
        hi = max(first_high[child], last_high[child]) + correction_high[child]
        receiving.append(PowerInterval(low=lower(lo), high=upper(hi)))
        sending.append(PowerInterval(low=lower(lo + own_low), high=upper(hi + own_high)))
        for demand in (first_low, first_high, last_low, last_high):
            demand[parent] += demand[child]
        correction_low[parent] += correction_low[child] + own_low
        correction_high[parent] += correction_high[child] + own_high
    return BranchReactivePowerBounds(tuple(reversed(sending)), tuple(reversed(receiving)))


def _terminal_import_lower_bounds(
    network: RadialEnvelope,
    initial_p_mw: tuple[PowerInterval, ...],
    final_p_mw: tuple[PowerInterval, ...],
    branch_current_pu_bounds: tuple[PowerInterval, ...],
    *,
    at_parent: bool,
) -> tuple[float, ...]:
    if (
        len(initial_p_mw) != len(network.buses)
        or len(final_p_mw) != len(network.buses)
        or (
            (at_parent or branch_current_pu_bounds)
            and (
                len(branch_current_pu_bounds) != len(network.branches)
                or any(current.low < 0 for current in branch_current_pu_bounds)
            )
        )
    ):
        raise ValueError("branch balance requires matching demand and current axes")

    def signed_lower(value: PowerInterval) -> Fraction:
        return -Fraction(value.high) if at_parent else Fraction(value.low)

    initial = list(map(signed_lower, initial_p_mw))
    final = list(map(signed_lower, final_p_mw))
    losses = [Fraction(0)] * len(network.buses)
    bounds = [0.0] * len(network.branches)
    base = Fraction(network.base_mva)
    for index in reversed(range(len(network.branches))):
        branch = network.branches[index]
        parent, child = branch.parent, branch.child
        loss = Fraction(0)
        if branch_current_pu_bounds:
            current = branch_current_pu_bounds[index]
            if at_parent:
                loss = -base * Fraction(branch.r_pu) * Fraction(current.high) ** 2
            else:
                loss = base * Fraction(branch.r_pu) * Fraction(current.low) ** 2
        terminal_loss = losses[child] + loss if at_parent else losses[child]
        bounds[index] = lower(min(initial[child], final[child]) + terminal_loss)
        initial[parent] += initial[child]
        final[parent] += final[child]
        losses[parent] += losses[child] + loss
    return tuple(bounds)
