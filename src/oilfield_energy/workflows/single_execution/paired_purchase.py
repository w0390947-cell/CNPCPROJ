"""Bound the change in native-clock PCC purchases for a paired finite window."""

from fractions import Fraction
from math import ceil

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import certified_ac_loss_bounds
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    ACPathCertificate,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import DeviceBox, TubeCommand

from .contracts_unified import UnifiedDomain
from .finite_backup import certify_finite_minute


def _require_receiving_pcc(proof: ACBoxCertificate | ACPathCertificate) -> None:
    if proof.pcc_p_mw is None or proof.pcc_p_mw.low < 0:
        raise ValueError("paired purchase requires nonnegative certified PCC power")


def _sampled_minute_loss(
    network: RadialEnvelope,
    proof: ACBoxCertificate | ACPathCertificate,
    count: int,
) -> tuple[Fraction, Fraction]:
    _require_receiving_pcc(proof)
    segments = (
        ((Fraction(0), Fraction(1), proof),)
        if isinstance(proof, ACBoxCertificate)
        else tuple(
            (Fraction(row.start_fraction), Fraction(row.end_fraction), row.enclosure)
            for row in proof.segments
        )
    )
    lo = hi = Fraction(0)
    for start, stop, certificate in segments:
        samples = ceil(stop * count) - ceil(start * count)
        loss, _ = certified_ac_loss_bounds(network, certificate)
        lo += samples * Fraction(loss.low)
        hi += samples * Fraction(loss.high)
    return lo / count, hi / count


def certified_window_purchase_change(
    domain: UnifiedDomain,
    initial: DeviceBox,
    start: int,
    proposal: tuple[TubeCommand, ...],
    *,
    sample_seconds: int = 1,
) -> PowerInterval:
    """Compare two certified command sequences with the same admissible loads.

    At a nonexporting PCC, balance cancels the common load. Use the AC
    envelopes for the remaining change in losses and the certified affine
    actuator endpoints for the sampled change in device energy.
    """
    backup = domain.finite_backup
    stop = start + len(proposal)
    if (
        backup is None
        or not 0 <= start < stop <= len(backup.commands)
        or domain.devices.step_minutes != 1
        or not 1 <= sample_seconds <= 60
        or 60 % sample_seconds
    ):
        raise ValueError(
            "paired purchase requires a finite window and an aligned minute clock"
        )
    count = 60 // sample_seconds
    weight = Fraction(count + 1, 2 * count)
    reference_box = candidate_box = initial
    common_prefix = True
    storage = tuple(row.kind == "storage" for row in domain.devices.resources)
    low = high = Fraction(0)
    for minute, command in enumerate(proposal, start):
        reference_command = backup.commands[minute]
        _, reference_end, reference_proof = certify_finite_minute(
            domain,
            backup,
            reference_box,
            minute,
            reference_command,
            storage,
            False,
        )
        if common_prefix and command == reference_command:
            _require_receiving_pcc(reference_proof)
            reference_box = candidate_box = reference_end
            continue
        common_prefix = False
        _, candidate_end, candidate_proof = certify_finite_minute(
            domain,
            backup,
            candidate_box,
            minute,
            command,
            storage,
            False,
        )
        ref_loss_lo, ref_loss_hi = _sampled_minute_loss(
            domain.network, reference_proof, count
        )
        new_loss_lo, new_loss_hi = _sampled_minute_loss(
            domain.network, candidate_proof, count
        )
        low += new_loss_lo - ref_loss_hi
        high += new_loss_hi - ref_loss_lo
        for factor, reference, candidate in (
            (weight, reference_box, candidate_box),
            (1 - weight, reference_end, candidate_end),
        ):
            for old, new in zip(reference.p_mw, candidate.p_mw, strict=True):
                low += factor * (Fraction(old.low) - Fraction(new.high))
                high += factor * (Fraction(old.high) - Fraction(new.low))
        reference_box, candidate_box = reference_end, candidate_end
    return PowerInterval(low=lower(low / 60), high=upper(high / 60))
