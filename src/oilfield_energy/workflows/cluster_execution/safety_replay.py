"""Deterministic replay checks that saved evidence belongs to this control chain."""

# pyright: strict
from collections.abc import Iterable
from hashlib import sha256

from .contracts_safety import ClusterSafetyEvidence, ClusterSafetyStep
from .safety_controller import ClusterSafetyController
from .safety_verification import ContinuationVerifier


def replay_cluster_safety(
    evidence: ClusterSafetyEvidence, *, recorded_steps: Iterable[ClusterSafetyStep] | None = None,
) -> int:
    """Recompute saved transitions in order, optionally from a streamed journal.

    Returns the number of executed minutes so callers can check expected coverage.
    """
    if recorded_steps is not None and evidence.steps:
        raise ValueError("replay requires one source of minute records")
    if evidence.initial_continuation is None:
        raise ValueError("no initial continuation to replay")
    # Recheck even unexecuted suffixes directly from the saved commands/boxes.
    verifier = ContinuationVerifier(evidence.domain)
    verified: set[bytes] = set()
    for continuation in (
        evidence.initial_continuation,
        *evidence.continuations,
        *(event.successor for event in evidence.reserve_events),
    ):
        identity = sha256(continuation.model_dump_json().encode("utf-8")).digest()
        if identity not in verified:
            verifier.verify(continuation)
            verified.add(identity)
    initial = evidence.initial_continuation
    controller = ClusterSafetyController(
        evidence.domain, build_finite_backup=(lambda _: initial) if initial.valid_until_minute is not None else None,
    )
    if controller.plan != evidence.initial_continuation:
        raise ValueError("initial continuation replay differs")
    events = {e.start_minute: e for e in evidence.reserve_events}
    if len(events) != len(evidence.reserve_events):
        raise ValueError("duplicate reserve event start")
    for recorded in evidence.steps if recorded_steps is None else recorded_steps:
        if recorded.minute in events:
            if controller.accept_reserve_event() != events[recorded.minute]:
                raise ValueError("reserve acceptance replay differs")
        actual = controller.advance(
            recorded.observed,
            recorded.command_base_proposal if recorded.device_command_receipts else
            recorded.commands if recorded.source == "economic" else None,
            recorded.reason,
            external=tuple(t.external for t in recorded.simulation if t.external is not None)
            if any(t.external is not None for t in recorded.simulation) else None,
            reserve_requests=tuple(a.requested_pcc_up_mw for a in recorded.activation)
            if recorded.activation
            else None,
            command_energy_bounds=recorded.command_energy_bounds,
        )
        if not recorded.simulation:
            actual = actual.model_copy(update={"simulation": ()})
        if actual != recorded:
            raise ValueError(
                f"executed safety replay differs at minute {recorded.minute}"
            )
        controller.steps.clear()
    if controller.minute in events:
        if controller.accept_reserve_event() != events[controller.minute]:
            raise ValueError("pending reserve acceptance replay differs")
    if (
        tuple(controller.plans) != evidence.continuations
        or tuple(controller.events) != evidence.reserve_events
    ):
        raise ValueError("continuation/event journal replay differs")
    if controller.failure and controller.failure != evidence.failure:
        raise ValueError("external stop reason differs")
    if evidence.task_history is not None and (
        tuple(controller.task_history) != evidence.task_history
    ):
        raise ValueError("reserve task history replay differs")
    return controller.minute
