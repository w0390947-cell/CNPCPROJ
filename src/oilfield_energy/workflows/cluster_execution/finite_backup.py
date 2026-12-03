"""Certify a time-indexed cluster fallback through the end of a finite study."""

from collections.abc import Callable

from oilfield_energy.modules.resources.api import point_box, tube_hull
from oilfield_energy.modules.resources.contracts import DeviceBox, MultiDeviceBox, TubeCommand

from .contracts_safety import ClusterContinuation, ClusterSafetyDomain, JointPathCertificate
from .safety_certificates import certify_physical_step
from .safety_network import NetworkCertificateCache


def certify_finite_step(
    domain: ClusterSafetyDomain, start: tuple[DeviceBox, ...], commands: tuple[TubeCommand, ...],
    minute: int, *, network_verifier: NetworkCertificateCache | None = None,
) -> JointPathCertificate:
    if not 0 <= minute < len(domain.regions[0].forecasts):
        raise ValueError("finite cluster command is outside the study clock")
    proof = certify_physical_step(domain, start, commands, minute, network_verifier=network_verifier)
    verify_finite_energy(domain, proof.endpoints, minute + 1)
    return proof


def verify_finite_energy(domain: ClusterSafetyDomain, boxes: tuple[DeviceBox, ...], minute: int) -> None:
    for target in domain.energy_targets:
        if target.minute != minute:
            continue
        i = next(i for i, r in enumerate(domain.regions) if r.region == target.region)
        box = boxes[i]
        assert isinstance(box, MultiDeviceBox)
        energy = box.storage_energy_mwh[target.device_id]
        if not target.low_mwh <= energy.low <= energy.high <= target.high_mwh:
            raise ValueError(f"backup energy target unproven ({target.region}/{target.device_id}, minute {target.minute})")


def finite_continuation(
    domain: ClusterSafetyDomain, minute: int, initial: tuple[DeviceBox, ...],
    commands: tuple[tuple[TubeCommand, ...], ...], steps: tuple[JointPathCertificate, ...],
) -> ClusterContinuation:
    return ClusterContinuation(
        context_id=domain.context_id, start_minute=minute, initial=initial,
        commands=commands, steps=steps, terminal=steps[-1].endpoints if steps else initial,
        terminal_commands=(), terminal_proof_digest="", valid_until_minute=len(domain.regions[0].forecasts),
    )


def rejoin_finite_backup(
    domain: ClusterSafetyDomain, retained: ClusterContinuation, minute: int,
    initial: tuple[DeviceBox, ...], proposal: tuple[TubeCommand, ...] | None = None,
    *, network_verifier: NetworkCertificateCache | None = None,
) -> ClusterContinuation:
    end = retained.valid_until_minute
    if end is None or not retained.start_minute <= minute <= end:
        raise ValueError("no finite continuation covers the current minute")
    verify_finite_energy(domain, initial, minute)
    current = initial
    steps: list[JointPathCertificate] = []
    commands: list[tuple[TubeCommand, ...]] = []
    for at in range(minute, end):
        offset = at - retained.start_minute
        enclosing = retained.steps[offset - 1].endpoints if offset else retained.initial
        can_keep_command = at != minute or proposal is None or proposal == retained.commands[offset]
        # The retained proof encloses every starting state in its certified box.
        if can_keep_command and all(tube_hull(old, new) == old for old, new in zip(enclosing, current, strict=True)):
            commands.extend(retained.commands[offset:])
            steps.extend(retained.steps[offset:])
            break
        if at - minute >= domain.policy.maximum_return_minutes:
            raise ValueError(f"safe return to the retained finite backup unproven by minute {at}")
        command = proposal if at == minute and proposal is not None else retained.commands[offset]
        proof = certify_finite_step(domain, current, command, at, network_verifier=network_verifier)
        commands.append(command)
        steps.append(proof)
        current = proof.endpoints
    return finite_continuation(domain, minute, initial, tuple(commands), tuple(steps))


FiniteBackupBuilder = Callable[[ClusterSafetyDomain], ClusterContinuation]


def certify_finite_initial(
    domain: ClusterSafetyDomain, build: FiniteBackupBuilder,
) -> ClusterContinuation:
    plan = build(domain)
    if (plan.context_id != domain.context_id or plan.start_minute != 0
            or plan.valid_until_minute != len(domain.regions[0].forecasts)
            or plan.initial != tuple(point_box(r.initial) for r in domain.regions)):
        raise ValueError("finite backup does not bind the declared startup state and complete study")
    return plan
