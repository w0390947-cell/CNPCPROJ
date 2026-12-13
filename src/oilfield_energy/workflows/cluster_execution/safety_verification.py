"""Check saved fixed-command continuations without repeating their search.

These checks reuse the authoritative device and AC certifiers. They verify the
stored witness and task binding, not the physical validity of the model itself.
"""

# pyright: strict
from oilfield_energy.modules.dispatch.contracts import ReserveRecoveryTask
from oilfield_energy.modules.resources.contracts import DeviceBox

from .contracts_safety import ClusterContinuation, ClusterSafetyDomain
from .finite_backup import certify_finite_step, verify_finite_energy
from .safety_certificates import TerminalCertificateCache, certify_step, settled
from .safety_network import bind_cluster_domain
from .safety_reserve import certify_state_reserve


def continuation_box_at(
    continuation: ClusterContinuation, minute: int
) -> tuple[DeviceBox, ...]:
    """The invariant terminal hold covers deadlines beyond the finite prefix."""
    offset = minute - continuation.start_minute
    if offset < 0:
        raise ValueError("task deadline precedes retained continuation")
    if offset == 0:
        return continuation.initial
    if offset <= len(continuation.steps):
        return continuation.steps[offset - 1].endpoints
    if continuation.valid_until_minute is not None:
        raise ValueError("task deadline follows the finite continuation")
    return continuation.terminal


def verify_task_deadlines(
    domain: ClusterSafetyDomain,
    continuation: ClusterContinuation,
    tasks: tuple[ReserveRecoveryTask, ...],
) -> None:
    """Bind every outstanding task to its original deadline and retained box.

    The controller only passes constructed continuations with a certified
    terminal. For an untrusted stored witness, use verify_cluster_continuation.
    Joint response/support certification is stronger than separate directions.
    """
    if continuation.context_id != domain.context_id:
        raise ValueError("task continuation context differs")
    deadlines: set[int] = set()
    regions = {r.region: r for r in domain.regions}
    for task in tasks:
        if task.status == "recovered":
            continue
        region = regions.get(task.region)
        if region is None or task.required_mw > region.required_reserve_mw:
            raise ValueError("task reserve commitment is outside the frozen domain")
        deadlines.add(task.deadline_minute)
    for minute in sorted(deadlines):
        boxes = continuation_box_at(continuation, minute)
        certificate = certify_state_reserve(domain, boxes, minute)
        if certificate is None or certificate.status != "certified":
            raise ValueError(
                f"task original deadline {minute} has no retained response/support proof"
            )


def verify_cluster_continuation(
    domain: ClusterSafetyDomain,
    continuation: ClusterContinuation,
    *,
    tasks: tuple[ReserveRecoveryTask, ...] = (),
) -> int:
    """Recheck all saved boxes, commands, terminal identity and task deadlines.

    This verifies the stored witness, including its unexecuted suffix; no
    midpoint simulation or new candidate search substitutes for a saved box.
    """
    return ContinuationVerifier(domain).verify(continuation, tasks=tasks)


class ContinuationVerifier:
    """Verify several stored witnesses for one invocation and one declared domain."""

    def __init__(self, domain: ClusterSafetyDomain) -> None:
        self._domain = domain
        self._context_id = bind_cluster_domain(domain).context_id
        self._terminal_verifier = TerminalCertificateCache()

    def verify(
        self,
        continuation: ClusterContinuation,
        *,
        tasks: tuple[ReserveRecoveryTask, ...] = (),
    ) -> int:
        domain = self._domain
        if (
            continuation.context_id != self._context_id
            or continuation.context_id != domain.context_id
        ):
            raise ValueError("continuation does not belong to the declared domain")
        if len(continuation.commands) != len(continuation.steps):
            raise ValueError("continuation command/step axes differ")
        finite = domain.policy.terminal_boundary == "study_end"
        if finite:
            if continuation.valid_until_minute != len(domain.regions[0].forecasts):
                raise ValueError("backup must cover the declared finite study")
            verify_finite_energy(domain, continuation.initial, continuation.start_minute)
        else:
            if continuation.valid_until_minute is not None:
                raise ValueError("an invariant continuation cannot end at the study boundary")
            digest = self._terminal_verifier(domain, continuation.terminal_commands)
            if digest != continuation.terminal_proof_digest:
                raise ValueError("continuation terminal proof digest differs")
        checker = certify_finite_step if finite else certify_step
        boxes = continuation.initial
        for offset, (commands, stored) in enumerate(
            zip(continuation.commands, continuation.steps, strict=True)
        ):
            checked = checker(
                domain, boxes, commands, continuation.start_minute + offset
            )
            if checked != stored:
                raise ValueError(
                    f"saved continuation step {offset} differs from whole-box proof"
                )
            boxes = checked.endpoints
        if boxes != continuation.terminal or (not finite and not settled(domain, boxes, continuation.terminal_commands)):
            raise ValueError("continuation final box is not its certified terminal subset")
        verify_task_deadlines(domain, continuation, tasks)
        return len(continuation.steps)
