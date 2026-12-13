"""Causal revision, deadline, and replay handling for an admitted packet."""

from collections.abc import Callable
from dataclasses import replace
from math import isfinite

from oilfield_energy.modules.resources.contracts import MultiDeviceModel, RenewableHoldSchedule
from oilfield_energy.modules.studies.contracts import ExternalCycle

from .contracts_renewable_forecast import (
    ForecastAdmissionProof,
    RenewableRevisionDecision,
    RenewableRevisionInput,
    RenewableRevisionSlot,
)
from .renewable_forecast_bounds import tighten_renewable_packet_forecast
from .renewable_packet_execution import PreparedRenewablePacket, renewable_packet_availability


def _revision_input(
    packet: PreparedRenewablePacket,
    slot: RenewableRevisionSlot,
    model: MultiDeviceModel,
    external: ExternalCycle,
) -> RenewableRevisionInput:
    offset, second = divmod(slot.observed_second, 60)
    bases = packet.admission.proposal.measurement_bases
    if (
        bases is None
        or bases[offset].bus_ids != external.bus_ids
        or bases[offset].resource_ids != external.resource_ids
    ):
        raise ValueError("renewable feedback measurement identities differ from the admitted axes")
    tightened = tighten_renewable_packet_forecast(
        packet.forecasts[offset],
        bases[offset],
        model,
        external.policy,
        second,
        external.samples[second - 1],
        external.samples[second],
    )
    first, second_bounds, incoming = packet.forecasts
    forecasts = (
        (tightened, second_bounds, incoming) if offset == 0 else (first, tightened, incoming)
    )
    return RenewableRevisionInput(
        packet.start_minute,
        slot,
        packet.references,
        packet.schedule,
        forecasts,
        renewable_packet_availability(forecasts),
    )


def _certify_revision(
    packet: PreparedRenewablePacket,
    inputs: RenewableRevisionInput,
    schedule: RenewableHoldSchedule,
    deadline_at: float | None,
) -> ForecastAdmissionProof:
    if set(schedule.resource_ids) != set(packet.schedule.resource_ids):
        raise ValueError("renewable packet revision must preserve the released device axes")
    remaining = (
        slot.release_second
        for slot in packet.admission.proposal.revision_slots
        if slot.release_second > inputs.slot.release_second
    )
    if any(second not in schedule.seconds[:-1] for second in remaining):
        raise ValueError("renewable revision removes a later configured command knot")
    return packet.verifier.certify(
        schedule,
        inputs.slot.release_second,
        inputs.availability,
        deadline_at,
        inputs.forecasts,
        retained=packet.schedule,
    )


def revise_renewable_packet_minute(
    packet: PreparedRenewablePacket,
    minute: int,
    model: MultiDeviceModel,
    external: ExternalCycle,
    clock: Callable[[], float],
    propose: Callable[[RenewableRevisionInput], RenewableHoldSchedule | None] | None,
    replay: tuple[RenewableRevisionDecision, ...] | None,
) -> tuple[PreparedRenewablePacket, tuple[RenewableRevisionDecision, ...]]:
    """Apply only proved revisions. Replay uses archived decisions, never current elapsed time."""
    slots = tuple(
        slot
        for slot in packet.admission.proposal.revision_slots
        if packet.start_minute + slot.release_second // 60 == minute
    )
    if slots and (external.policy.step_seconds != 1 or external.start_second != 60 * minute):
        raise ValueError("renewable revision observations require the admitted native minute")
    if replay is not None:
        if propose is not None or tuple(decision.slot for decision in replay) != slots:
            raise ValueError("renewable revision replay differs from the configured event clock")
        for decision in replay:
            if decision.status != "adopted":
                continue
            assert decision.schedule is not None
            inputs = _revision_input(packet, decision.slot, model, external)
            if _certify_revision(packet, inputs, decision.schedule, None) != decision.proof:
                raise ValueError("recorded renewable revision proof does not recompute")
            packet = replace(packet, schedule=decision.schedule, forecasts=inputs.forecasts)
        return packet, replay

    decisions: list[RenewableRevisionDecision] = []
    for slot in slots:
        started = clock()
        deadline = started + slot.budget_seconds
        candidate = None
        proof = None
        reason = "renewable revision solver unavailable"
        inputs = None
        if propose is not None:
            try:
                inputs = _revision_input(packet, slot, model, external)
                if clock() <= deadline:
                    candidate = propose(inputs)
                    if candidate is not None:
                        proof = _certify_revision(packet, inputs, candidate, deadline)
                    else:
                        reason = "no renewable revision candidate"
            except (ValueError, RuntimeError, FloatingPointError) as error:
                reason = str(error) or "renewable revision failed"
        elapsed = clock() - started
        if not isfinite(elapsed) or elapsed < 0:
            raise ValueError("renewable revision requires a finite monotonic clock")
        if elapsed > slot.budget_seconds:
            reason, proof = "renewable revision exceeded its command deadline", None
        if proof is None:
            decisions.append(
                RenewableRevisionDecision(
                    slot=slot,
                    elapsed_seconds=elapsed,
                    status="retained",
                    reason=reason,
                )
            )
        else:
            assert inputs is not None and candidate is not None
            packet = replace(packet, schedule=candidate, forecasts=inputs.forecasts)
            decisions.append(
                RenewableRevisionDecision(
                    slot=slot,
                    elapsed_seconds=elapsed,
                    status="adopted",
                    schedule=candidate,
                    proof=proof,
                )
            )
    return packet, tuple(decisions)
