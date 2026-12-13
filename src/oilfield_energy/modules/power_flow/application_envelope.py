"""Banach self-map certificate for every PQ injection in a radial input box.

Floating iterations only propose a centre. All acceptance inequalities are
recomputed with exact rational arithmetic and outward square-root bounds.
See docs/modeling/Conditional_Closed_Loop.md for the map and its assumptions.
"""

from dataclasses import dataclass
from fractions import Fraction as F
from functools import lru_cache
from math import acos, isfinite, tan

from oilfield_energy.kernel.enclosures import lower, magnitude, upper

from .contracts_envelope import (
    ACBoxCertificate,
    ACPointObservation,
    PowerInterval,
    RadialEnvelope,
)


@dataclass(frozen=True)
class _Complex:
    real: F = F(0)
    imag: F = F(0)

    def __add__(self, other: "_Complex") -> "_Complex":
        return _Complex(self.real + other.real, self.imag + other.imag)

    def __sub__(self, other: "_Complex") -> "_Complex":
        return _Complex(self.real - other.real, self.imag - other.imag)

    def __mul__(self, other: "_Complex") -> "_Complex":
        return _Complex(
            self.real * other.real - self.imag * other.imag,
            self.real * other.imag + self.imag * other.real,
        )

    def scale(self, factor: F) -> "_Complex":
        return _Complex(self.real * factor, self.imag * factor)

    def conjugate(self) -> "_Complex":
        return _Complex(self.real, -self.imag)

    def divide(self, other: "_Complex") -> "_Complex":
        return (self * other.conjugate()).scale(1 / (other.real**2 + other.imag**2))

    def norm(self) -> tuple[F, F]:
        return magnitude(self.real, self.imag)


@dataclass(frozen=True)
class _BranchCoefficients:
    parent: int
    child: int
    inverse_tap: F
    impedance: _Complex
    impedance_upper: F


def _injection_current(demand: _Complex, voltage: _Complex, shunt: F) -> _Complex:
    # A transit bus has no constant-power current. Only evaluate terms whose
    # coefficients are nonzero, keeping both components in exact arithmetic.
    current = demand.divide(voltage).conjugate() if demand.real or demand.imag else _Complex()
    if not shunt:
        return current
    return _Complex(current.real - shunt * voltage.imag, current.imag + shunt * voltage.real)


@lru_cache(maxsize=32)
def _branch_coefficients(network: RadialEnvelope) -> tuple[_BranchCoefficients, ...]:
    """Reuse the exact coefficients of an immutable network across demand boxes."""
    branches: list[_BranchCoefficients] = []
    for line in network.branches:
        impedance = _Complex(F(line.r_pu), F(line.x_pu))
        branches.append(_BranchCoefficients(
            line.parent, line.child, 1 / F(line.tap), impedance, impedance.norm()[1],
        ))
    return tuple(branches)


def _centre(network: RadialEnvelope, demand: list[_Complex]) -> tuple[complex, ...]:
    return _point_voltages(
        network, tuple(complex(float(s.real), float(s.imag)) for s in demand)
    )


def _point_voltages(
    network: RadialEnvelope, demand: tuple[complex, ...]
) -> tuple[complex, ...]:
    n, slack = len(network.buses), network.slack
    slack_voltage = complex(network.slack_voltage_pu)
    voltage = [slack_voltage] * n
    conjugate_demand = tuple(s.conjugate() for s in demand)
    shunt_admittance = tuple(1j * b / network.base_mva for b in network.shunt_q_mvar)
    # These coefficients are constant throughout one solve. Preserve the
    # original divisions and the topological order within each sweep.
    branches = tuple(
        (line.parent, line.child, line.tap, complex(line.r_pu, line.x_pu))
        for line in network.branches
    )
    for _ in range(200):
        current = [
            s / v.conjugate() + y * v
            for s, v, y in zip(conjugate_demand, voltage, shunt_admittance, strict=True)
        ]
        for parent, child, tap, _ in reversed(branches):
            current[parent] += current[child] / tap
        updated = voltage.copy()
        updated[slack] = slack_voltage
        for parent, child, tap, impedance in branches:
            updated[child] = updated[parent] / tap - impedance * current[child]
        if any(
            not isfinite(v.real) or not isfinite(v.imag) or abs(v) < 1e-12
            for v in updated
        ):
            raise ValueError("no finite nonzero voltage centre")
        change = max(abs(a - b) for a, b in zip(updated, voltage, strict=True))
        voltage = updated
        if change < 1e-13:
            break
    return tuple(voltage)


def radial_point_observation(
    network: RadialEnvelope, p_mw: tuple[float, ...], q_mvar: tuple[float, ...],
    *, branch_powers: bool = False,
) -> "ACPointObservation":
    """Fixed-demand floating AC response for numerical proposals, not a certificate."""
    if len(p_mw) != len(network.buses) or len(q_mvar) != len(network.buses):
        raise ValueError("point demand bus axis differs")
    demand = tuple(
        complex(p, q) / network.base_mva for p, q in zip(p_mw, q_mvar, strict=True)
    )
    voltage = _point_voltages(network, demand)
    current = [
        s.conjugate() / v.conjugate() + 1j * b / network.base_mva * v
        for s, v, b in zip(demand, voltage, network.shunt_q_mvar, strict=True)
    ]
    for line in reversed(network.branches):
        current[line.parent] += current[line.child] / line.tap
    if any(
        abs(
            voltage[line.child]
            - (
                voltage[line.parent] / line.tap
                - complex(line.r_pu, line.x_pu) * current[line.child]
            )
        )
        > 1e-9
        for line in network.branches
    ):
        raise ValueError("fixed-demand AC iteration did not converge")
    power = (
        voltage[network.slack] * current[network.slack].conjugate() * network.base_mva
    )
    sending = tuple(
        voltage[line.parent] / line.tap * current[line.child].conjugate()
        for line in network.branches
    )
    receiving = tuple(
        voltage[line.child] * current[line.child].conjugate()
        for line in network.branches
    )
    terminal_powers = {
        "sending_p_mw": tuple(s.real * network.base_mva for s in sending),
        "sending_q_mvar": tuple(s.imag * network.base_mva for s in sending),
        "receiving_p_mw": tuple(s.real * network.base_mva for s in receiving),
        "receiving_q_mvar": tuple(s.imag * network.base_mva for s in receiving),
    } if branch_powers else {}
    return ACPointObservation(
        voltage_pu=tuple(abs(v) for v in voltage),
        sending_mva=tuple(abs(s) * network.base_mva for s in sending),
        receiving_mva=tuple(abs(s) * network.base_mva for s in receiving),
        pcc_p_mw=float(power.real),
        pcc_q_mvar=float(power.imag),
        **terminal_powers,
    )


def radial_point_response(
    network: RadialEnvelope, p_mw: tuple[float, ...], q_mvar: tuple[float, ...]
) -> tuple[float, float]:
    observation = radial_point_observation(network, p_mw, q_mvar)
    return observation.pcc_p_mw, observation.pcc_q_mvar


def radial_proposal_margins(
    network: RadialEnvelope,
    p_mw: tuple[PowerInterval, ...],
    q_mvar: tuple[PowerInterval, ...],
) -> tuple[float, ...]:
    """Cheap corner screening for a numerical proposer, never an interval proof.

    Mixed bus corners and inter-sample points still require certify_ac_box.
    This keeps a greedy P correction from exhausting Q headroom during startup.
    """
    margins: list[float] = []
    tangent = tan(acos(network.pf_min))
    for high_p, high_q in ((False, False), (False, True), (True, False), (True, True)):
        p, q = radial_point_response(
            network,
            tuple(x.high if high_p else x.low for x in p_mw),
            tuple(x.high if high_q else x.low for x in q_mvar),
        )
        margins.extend(
            (
                p - network.pcc_min_mw - 1e-5,
                network.pcc_max_mw - p - 1e-5,
            )
        )
        if network.enforce_power_factor:
            margins.extend((tangent * p - q - 1e-5, tangent * p + q - 1e-5))
    return tuple(margins)


@lru_cache(maxsize=4096)
def certify_ac_box(
    network: RadialEnvelope,
    p_mw: tuple[PowerInterval, ...],
    q_mvar: tuple[PowerInterval, ...],
) -> ACBoxCertificate:
    """Certify the whole demand box, including shunts, taps and both branch ends.

    This proves a quasi-static high-voltage AC solution, not electromagnetic
    stability or selection of that solution by a physical transient system.
    Failure of this sufficient test says unproven, never physically infeasible.
    """
    return _certify_ac_box(network, p_mw, q_mvar, branch_power=False)[0]


def certify_ac_box_with_branch_power(
    network: RadialEnvelope,
    p_mw: tuple[PowerInterval, ...],
    q_mvar: tuple[PowerInterval, ...],
) -> tuple[ACBoxCertificate, tuple[PowerInterval, ...]]:
    """Also enclose sending-end MW in branch order, positive from parent to child.

    A nonempty power axis uses the same AC solution enclosure as the certificate.
    It can be available even when that enclosure fails an engineering limit.
    """
    return _certify_ac_box(network, p_mw, q_mvar, branch_power=True)


def _certify_ac_box(
    network: RadialEnvelope,
    p_mw: tuple[PowerInterval, ...],
    q_mvar: tuple[PowerInterval, ...],
    *,
    branch_power: bool,
) -> tuple[ACBoxCertificate, tuple[PowerInterval, ...]]:
    n = len(network.buses)
    if len(p_mw) != n or len(q_mvar) != n:
        raise ValueError("AC box bus axis differs from network")
    base = F(network.base_mva)
    branches = _branch_coefficients(network)
    half_per_unit = 1 / (2 * base)
    demand: list[_Complex] = []
    uncertainty: list[F] = []
    for p, q in zip(p_mw, q_mvar, strict=True):
        p_low, p_high, q_low, q_high = F(p.low), F(p.high), F(q.low), F(q.high)
        demand.append(_Complex((p_low + p_high) * half_per_unit, (q_low + q_high) * half_per_unit))
        if p_low == p_high and q_low == q_high:
            uncertainty.append(F(0))
        else:
            uncertainty.append(magnitude(
                (p_high - p_low) * half_per_unit, (q_high - q_low) * half_per_unit,
            )[1])
    try:
        proposed = _centre(network, demand)
    except (ValueError, ZeroDivisionError, OverflowError):
        return ACBoxCertificate(certified=False, reason="voltage centre unavailable"), ()
    v = [_Complex(F(z.real), F(z.imag)) for z in proposed]
    norms = [z.norm() for z in v]
    source = network.slack_voltage_bounds_pu
    source_radius = (
        max(
            F(network.slack_voltage_pu) - F(source.low),
            F(source.high) - F(network.slack_voltage_pu),
        )
        if source
        else F(0)
    )
    shunts = [F(q) / base for q in network.shunt_q_mvar]
    currents = [
        _injection_current(s, z, b)
        for s, z, b in zip(demand, v, shunts, strict=True)
    ]
    for line in reversed(branches):
        currents[line.parent] = currents[line.parent] + currents[line.child].scale(line.inverse_tap)
    mapped = v.copy()
    for line in branches:
        mapped[line.child] = (
            mapped[line.parent].scale(line.inverse_tap) - line.impedance * currents[line.child]
        )
    residual = [(a - b).norm()[1] for a, b in zip(mapped, v, strict=True)]
    # These exact bounds are independent of the trial disc radius.
    demand_norms = [s.norm()[1] for s in demand]
    demand_upper = [norm + delta for norm, delta in zip(demand_norms, uncertainty, strict=True)]
    shunt_norms = [abs(q) for q in shunts]
    minimum_voltage_squared = F(network.voltage_min_pu) ** 2
    # At most one solution whose bus magnitudes meet Vmin. This separate
    # pairwise bound makes adjacent accepted discs refer to the same branch;
    # existence and safety still come from the self-map below, not from Vmin.
    unique_current = [
        F(0)
        if i == network.slack
        else demand_upper[i] / minimum_voltage_squared + shunt_norms[i]
        for i in range(n)
    ]
    for line in reversed(branches):
        unique_current[line.parent] += unique_current[line.child] * line.inverse_tap
    unique_gain = [F(0)] * n
    for line in branches:
        unique_gain[line.child] = (
            unique_gain[line.parent] * line.inverse_tap + line.impedance_upper * unique_current[line.child]
        )
    unique_gain_max = max(unique_gain)
    if unique_gain_max >= 1:
        return (
            ACBoxCertificate(certified=False, reason="high-voltage uniqueness bound unavailable"),
            (),
        )
    # The positive-floor check below excludes any centre with zero lower magnitude.
    inverse_voltage_demand = [
        demand_norm / floor if floor else F(0)
        for demand_norm, (floor, _) in zip(demand_norms, norms, strict=True)
    ]
    minimum_radius = F(0)
    # Radius proposals never enter acceptance without exact re-evaluation.
    last_reason = "no self-mapping contraction disc found"
    for exponent in range(-12, 0):
        for factor in (1, 2, 5):
            radius = F(factor, 10 ** (-exponent))
            if radius < minimum_radius:
                continue
            radii = [source_radius if i == network.slack else radius for i in range(n)]
            floors = [norms[i][0] - radii[i] for i in range(n)]
            if min(floors) <= 0:
                continue
            di = [
                (uncertainty[i] + inverse_voltage_demand[i] * radii[i]) / floors[i]
                + shunt_norms[i] * radii[i]
                for i in range(n)
            ]
            lipschitz = [
                F(0)
                if i == network.slack
                else demand_upper[i] / floors[i] ** 2 + shunt_norms[i]
                for i in range(n)
            ]
            for line in reversed(branches):
                di[line.parent] += di[line.child] * line.inverse_tap
                lipschitz[line.parent] += lipschitz[line.child] * line.inverse_tap
            dv, gain = [F(0)] * n, [F(0)] * n
            # The slack is an uncertain parameter, not an iterated unknown.
            # Its radius propagates through each tap; uniqueness is per source value.
            dv[network.slack] = source_radius
            for line in branches:
                dv[line.child] = dv[line.parent] * line.inverse_tap + line.impedance_upper * di[line.child]
                gain[line.child] = (
                    gain[line.parent] * line.inverse_tap + line.impedance_upper * lipschitz[line.child]
                )
            gain_max = max(gain)
            if gain_max >= 1:
                continue
            # With increasing trial radius, floors decrease and each error
            # bound di and dv is nondecreasing. Until this required radius is
            # reached, rebuilding the work arrays can only fail the self-map.
            minimum_radius = max(
                (residual[i] + dv[i] for i in range(n) if i != network.slack),
                default=F(0),
            )
            if minimum_radius > radius or residual[network.slack] + dv[network.slack] > source_radius:
                continue
            voltage_bounds = tuple(
                PowerInterval(low=lower(floors[i]), high=upper(norms[i][1] + radii[i]))
                for i in range(n)
            )
            branch_bounds: list[F] = []
            current_bounds: list[PowerInterval] = []
            sending_bounds: list[PowerInterval] = []
            for line in branches:
                parent, child, inverse_tap = line.parent, line.child, line.inverse_tap
                vmax = max(
                    (norms[parent][1] + radii[parent]) * inverse_tap,
                    norms[child][1] + radii[child],
                )
                cm = currents[child].norm()
                branch_bounds.append(vmax * (cm[1] + di[child]) * base)
                current_bounds.append(
                    PowerInterval(
                        low=lower(max(F(0), cm[0] - di[child])),
                        high=upper(cm[1] + di[child]),
                    )
                )
                if branch_power:
                    centre = (v[parent] * currents[child].conjugate()).real * base * inverse_tap
                    # Enclose V_parent/tap times conjugate(I_child), including the cross term.
                    spread = base * inverse_tap * (
                        norms[parent][1] * di[child] + radii[parent] * (cm[1] + di[child])
                    )
                    sending_bounds.append(PowerInterval(
                        low=lower(centre - spread), high=upper(centre + spread)
                    ))
            pcc = (
                currents[network.slack]
                .conjugate()
                .scale(F(network.slack_voltage_pu) * base)
            )
            # Product enclosure for (V0+dV0)*(I0+dI0), including the cross term.
            spread = base * (
                F(network.slack_voltage_pu) * di[network.slack]
                + source_radius
                * (currents[network.slack].norm()[1] + di[network.slack])
            )
            plow, phigh = pcc.real - spread, pcc.real + spread
            qlow, qhigh = pcc.imag - spread, pcc.imag + spread
            pf = F(network.pf_min)
            reasons: list[str] = []
            if any(
                F(x.low) < F(network.voltage_min_pu)
                or F(x.high) > F(network.voltage_max_pu)
                for x in voltage_bounds
            ):
                reasons.append("voltage envelope")
            if any(
                s > F(line.rating_mva)
                for s, line in zip(branch_bounds, network.branches, strict=True)
            ):
                reasons.append("branch envelope")
            if plow < F(network.pcc_min_mw) or phigh > F(network.pcc_max_mw):
                reasons.append("PCC import envelope")
            if network.enforce_power_factor and (
                plow < 0 or max(abs(qlow), abs(qhigh)) ** 2 * pf**2 > plow**2 * (1 - pf**2)
            ):
                reasons.append("power factor envelope")
            certificate = ACBoxCertificate(
                model="radial-ac-disc-v2" if source else "radial-ac-disc-v1",
                slack_voltage_input_pu=source,
                certified=not reasons,
                reason=", ".join(reasons),
                voltage_center=tuple((z.real, z.imag) for z in proposed),
                voltage_radius_pu=upper(max(radius, source_radius)),
                contraction_upper=upper(gain_max),
                high_voltage_uniqueness_upper=upper(unique_gain_max),
                voltage_bounds=voltage_bounds,
                branch_mva_upper=tuple(upper(x) for x in branch_bounds),
                branch_current_pu_bounds=tuple(current_bounds),
                pcc_p_mw=PowerInterval(low=lower(plow), high=upper(phigh)),
                pcc_q_mvar=PowerInterval(low=lower(qlow), high=upper(qhigh)),
            )
            return certificate, tuple(sending_bounds)
    return ACBoxCertificate(certified=False, reason=last_reason), ()
