"""Certify a time-indexed cluster fallback through the end of a finite study."""

from collections.abc import Callable

from oilfield_energy.modules.control.api import held_energy_return_commands
from oilfield_energy.modules.resources.api import (
    enclose_device_path,
    midpoint_state,
    point_box,
    tube_hull,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    MultiDeviceBox,
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)

from .contracts_safety import ClusterContinuation, ClusterSafetyDomain, JointPathCertificate
from .safety_certificates import certify_physical_step
from .safety_network import NetworkCertificateCache, model_at


class _EnergyMiss(ValueError):
    """Only an inventory miss may trigger the storage recourse below."""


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
            raise _EnergyMiss(f"backup energy target unproven ({target.region}/{target.device_id}, minute {target.minute})")


def finite_continuation(
    domain: ClusterSafetyDomain, minute: int, initial: tuple[DeviceBox, ...],
    commands: tuple[tuple[TubeCommand, ...], ...], steps: tuple[JointPathCertificate, ...],
) -> ClusterContinuation:
    return ClusterContinuation(
        context_id=domain.context_id, start_minute=minute, initial=initial,
        commands=commands, steps=steps, terminal=steps[-1].endpoints if steps else initial,
        terminal_commands=(), terminal_proof_digest="", valid_until_minute=len(domain.regions[0].forecasts),
    )


def _rejoin_power_schedule(
    domain: ClusterSafetyDomain, retained: ClusterContinuation,
    index: int, start: tuple[DeviceBox, ...],
) -> tuple[JointPathCertificate, ...]:
    """Reuse the identical electrical trajectory, integrating all remaining inventories anew."""
    anchor = retained.steps[index - 1].endpoints
    if any(
        (new.p_mw, new.q_mvar) != (old.p_mw, old.q_mvar)
        for new, old in zip(start, anchor, strict=True)
    ):
        raise ValueError("storage recovery did not rejoin the certified power trajectory")
    # With identical P/Q boxes, frozen commands and exogenous inputs, the
    # response, ramps, AC, receiving and capacity proofs are unchanged. The
    # energy integral and its interior extrema depend on the new opening SOC.
    suffix: list[JointPathCertificate] = []
    for old in retained.steps[index:]:
        pairs = tuple(
            enclose_device_path(model_at(region, old.minute), box, end.p_mw, end.q_mvar)
            for region, box, end in zip(domain.regions, start, old.endpoints, strict=True)
        )
        start = tuple(pair[0] for pair in pairs)
        verify_finite_energy(domain, start, old.minute + 1)
        suffix.append(old.model_copy(update={"endpoints": start, "paths": tuple(pair[1] for pair in pairs)}))
    return tuple(suffix)


def _recover_storage_tail(
    domain: ClusterSafetyDomain, retained: ClusterContinuation, minute: int,
    initial: tuple[DeviceBox, ...], proposal: tuple[TubeCommand, ...], opening: JointPathCertificate,
    network_verifier: NetworkCertificateCache | None,
) -> ClusterContinuation:
    """Keep the proposed first minute, rebuilding only affected PCS active commands."""
    offset = minute - retained.start_minute
    boundary = offset + domain.policy.maximum_return_minutes
    bridge = boundary < len(retained.commands)
    # Allow one extra zero command to settle any residual from inverting the
    # final ramp. The power interval must then match exactly, without epsilon.
    if bridge and domain.policy.maximum_return_minutes < 3:
        raise ValueError("storage recovery needs room to brake and settle")
    tail = retained.commands[offset + 1:boundary]
    anchor = retained.steps[boundary - 1].endpoints if bridge else retained.terminal
    paths: list[tuple[TubeCommand, ...]] = []
    adjusted = False
    for i, region in enumerate(domain.regions):
        commands = tuple(row[i] for row in tail)
        model = region.devices
        changed = {
            device.resource_id for j, device in enumerate(model.resources)
            if device.kind == "storage" and proposal[i].p_mw[j] != retained.commands[offset][i].p_mw[j]
        }
        changed.intersection_update(
            task.device_id for task in domain.energy_targets
            if task.region == region.region and task.minute == retained.valid_until_minute
        )
        if changed and isinstance(model, MultiDeviceModel):
            state = midpoint_state(opening.endpoints[i])
            assert isinstance(state, MultiDeviceState)
            # Aim for the retained terminal inventory. The midpoint is used
            # only for construction. Certification uses the entire state box.
            terminal = anchor[i]
            assert isinstance(terminal, MultiDeviceBox)
            targets = {key: terminal.storage_energy_mwh[key] for key in changed}
            if bridge:
              stop = commands[-1]
              zero = stop.model_copy(update={"p_mw": tuple(
                  0.0 if device.resource_id in changed else power
                  for device, power in zip(model.resources, stop.p_mw, strict=True)
              )})
              commands = (*held_energy_return_commands(
                  model, state, commands[:-1], targets, brake_at_boundary=frozenset(changed),
              ), zero)
            else:
              commands = held_energy_return_commands(model, state, commands, targets, interpolate_setpoint=True)
            adjusted = True
        paths.append(commands)
    if not adjusted:
        raise ValueError("no changed PCS with a terminal inventory task")
    revised = tuple(zip(*paths, strict=True))
    proofs = [opening]
    for at, row in enumerate(revised, minute + 1):
        proofs.append(certify_finite_step(domain, proofs[-1].endpoints, row, at, network_verifier=network_verifier))
    if bridge:
        proofs.extend(_rejoin_power_schedule(domain, retained, boundary, proofs[-1].endpoints))
        revised = (*revised, *retained.commands[boundary:])
    return finite_continuation(domain, minute, initial, (proposal, *revised), tuple(proofs))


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
            if (
                domain.policy.recover_storage_schedule and proposal is not None
                and not domain.device_command_events and domain.energy_targets
            ):
                return _recover_storage_tail(domain, retained, minute, initial, proposal, steps[0], network_verifier)
            raise ValueError(f"safe return to the retained finite backup unproven by minute {at}")
        command = proposal if at == minute and proposal is not None else retained.commands[offset]
        try:
            proof = certify_finite_step(domain, current, command, at, network_verifier=network_verifier)
        except _EnergyMiss:
            if (
                not domain.policy.recover_storage_schedule or proposal is None
                or not steps or at + 1 != end or domain.device_command_events
            ):
                raise
            return _recover_storage_tail(domain, retained, minute, initial, proposal, steps[0], network_verifier)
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
    receiving = {r.region: set(r.receiving_scope) for r in domain.regions if r.receiving_scope}
    parents = {
        r.region: r.required_parent_receiving_branches for r in domain.regions if r.required_parent_receiving_branches
    }
    if any(
        step.parent_receiving_branches_by_region != parents
        or receiving != {name: set(bounds) for name, bounds in step.receiving_lower_mw_by_region.items()}
        for step in plan.steps
    ):
        raise ValueError("finite backup lacks its declared regional receiving evidence")
    return plan
