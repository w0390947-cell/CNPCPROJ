"""Certify an affine net-demand path using the radial AC box calculation."""

from fractions import Fraction

from oilfield_energy.kernel.enclosures import lower, sum_binary, upper

from .application_envelope import certify_ac_box
from .application_loss_envelope import refine_ac_balance_certificate
from .contracts_ac_path import ACPathCertificate, ACPathSegment
from .contracts_envelope import ACBoxCertificate, PowerInterval, RadialEnvelope


def certify_sampled_ac_window(
    network: RadialEnvelope,
    p_samples_mw: tuple[tuple[PowerInterval, ...], ...],
    q_samples_mvar: tuple[tuple[PowerInterval, ...], ...],
) -> ACBoxCertificate:
    """Cover consecutive affine intervals on a common sample clock with one box.

    Rows are nodal interval bounds in network bus order. Every consecutive pair
    must bound its intervening loads and injections by affine interpolation.
    Totals are bounded per sample before taking the time hull.
    """
    if (
        len(p_samples_mw) < 2
        or len(p_samples_mw) != len(q_samples_mvar)
        or any(len(row) != len(network.buses) for row in (*p_samples_mw, *q_samples_mvar))
    ):
        raise ValueError("AC window requires aligned bus axes and at least two samples")

    def bounds(
        samples: tuple[tuple[PowerInterval, ...], ...],
    ) -> tuple[tuple[PowerInterval, ...], PowerInterval]:
        box = tuple(
            PowerInterval(low=min(v.low for v in axis), high=max(v.high for v in axis))
            for axis in zip(*samples, strict=True)
        )
        total = PowerInterval(
            low=lower(min(sum_binary(v.low for v in row) for row in samples)),
            high=upper(max(sum_binary(v.high for v in row) for row in samples)),
        )
        return box, total

    p, total_p = bounds(p_samples_mw)
    q, total_q = bounds(q_samples_mvar)
    return refine_ac_balance_certificate(network, certify_ac_box(network, p, q), total_p, total_q)


def certify_affine_ac_path(
    network: RadialEnvelope,
    initial_p_mw: tuple[PowerInterval, ...],
    initial_q_mvar: tuple[PowerInterval, ...],
    final_p_mw: tuple[PowerInterval, ...],
    final_q_mvar: tuple[PowerInterval, ...],
    *,
    maximum_bisections: int,
) -> ACBoxCertificate | ACPathCertificate:
    """Check all normalized times in [0, 1], with P (MW) and Q (Mvar) in network bus order.

    At any one time the demands must lie in the affine interpolation of the
    given endpoint intervals. Excessively wide boxes are bisected in time.
    """
    if not 0 <= maximum_bisections <= 5:
        raise ValueError("AC path bisection depth must lie between 0 and 5")
    if any(
        len(axis) != len(network.buses)
        for axis in (
            initial_p_mw,
            initial_q_mvar,
            final_p_mw,
            final_q_mvar,
        )
    ):
        raise ValueError("AC path demand axis differs from the network bus axis")

    segments: list[ACPathSegment] = []

    def enclose(start: Fraction, end: Fraction, depth: int) -> ACBoxCertificate:
        p, total_p = _interval_demands(initial_p_mw, final_p_mw, start, end)
        q, total_q = _interval_demands(initial_q_mvar, final_q_mvar, start, end)
        enclosure = refine_ac_balance_certificate(
            network, certify_ac_box(network, p, q), total_p, total_q
        )
        if enclosure.certified:
            segments.append(
                ACPathSegment(
                    start_fraction=float(start),
                    end_fraction=float(end),
                    enclosure=enclosure,
                )
            )
        elif depth:
            middle = (start + end) / 2
            left = enclose(start, middle, depth - 1)
            if not left.certified:
                return left
            return enclose(middle, end, depth - 1)
        return enclosure

    result = enclose(Fraction(0), Fraction(1), maximum_bisections)
    if not result.certified or len(segments) == 1:
        return result
    return ACPathCertificate.from_segments(tuple(segments))


def _interval_demands(
    initial: tuple[PowerInterval, ...],
    final: tuple[PowerInterval, ...],
    start: Fraction,
    end: Fraction,
) -> tuple[tuple[PowerInterval, ...], PowerInterval]:
    def at(time: Fraction) -> tuple[tuple[Fraction, Fraction], ...]:
        return tuple(
            (
                (1 - time) * Fraction(a.low) + time * Fraction(b.low),
                (1 - time) * Fraction(a.high) + time * Fraction(b.high),
            )
            for a, b in zip(initial, final, strict=True)
        )

    left, right = at(start), at(end)
    boxes = tuple(
        PowerInterval(low=lower(min(a[0], b[0])), high=upper(max(a[1], b[1])))
        for a, b in zip(left, right, strict=True)
    )
    # Sum at each end before taking time bounds to preserve simultaneous
    # increases and decreases at different buses.
    aggregate = PowerInterval(
        low=lower(min(sum((lo for lo, _ in side), Fraction()) for side in (left, right))),
        high=upper(max(sum((hi for _, hi in side), Fraction()) for side in (left, right))),
    )
    return boxes, aggregate
