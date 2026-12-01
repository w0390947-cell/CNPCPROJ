"""Certify an executable command suffix up to the selected simulation boundary."""

from collections.abc import Iterator
from hashlib import sha256
from itertools import islice

from oilfield_energy.modules.control.api import adjust_energy_checkpoint
from oilfield_energy.modules.dispatch.contracts import PQPlanningWitness, StorageEnergyCheckpoint
from oilfield_energy.modules.resources.api import certify_device_transition, midpoint_state, point_box, validate_device_box
from oilfield_energy.modules.resources.contracts import DeviceBox, DeviceState, TubeCommand

from .contracts_tasks import TaskContinuation
from .contracts_unified import FiniteBackup, UnifiedDomain, UnifiedPlanCertificate
from .load_dynamics import path_forecast
from .network import device_model_at, unified_network_box


_STORAGE_FRACTIONS = (1.0, 0.99, 0.9, 0.75, 0.5, 0.25, 0.0)


def _storage_fraction(command: TubeCommand, storage: tuple[bool, ...], fraction: float) -> TubeCommand:
    if fraction == 1.0:
        return command
    return command.model_copy(update={
        "p_mw": tuple(p * fraction if pcs else p for p, pcs in zip(command.p_mw, storage, strict=True)),
    })


def select_finite_backup(
    domain: UnifiedDomain, initial: DeviceState, witness: PQPlanningWitness,
    checkpoints: tuple[StorageEnergyCheckpoint, ...],
) -> UnifiedDomain:
    commands = tuple(c for t in range(witness.inputs.planning_steps) for c in witness.minute_commands(t))
    candidate = FiniteBackup(commands=commands, checkpoints=checkpoints)
    original = domain.model_copy(update={"finite_backup": candidate})
    # Economic dispatch can spend down to a physical limit. Try successively
    # smaller storage setpoints to leave room for the enclosed device response.
    # Only the full device/energy/AC proof may select a candidate.
    storage = tuple(r.kind == "storage" for r in domain.devices.resources)
    for fraction in _STORAGE_FRACTIONS if any(storage) else (1.0,):
        trial = original
        if fraction != 1.0:
            adjusted = tuple(_storage_fraction(c, storage, fraction) for c in commands)
            trial = original.model_copy(update={"finite_backup": candidate.model_copy(update={"commands": adjusted})})
        try:
            plan = certify_finite_plan(trial, point_box(initial), 0, (), repair_reference=True)
        except ValueError:
            continue
        return original.model_copy(update={"finite_backup": candidate.model_copy(update={"commands": plan.commands})})
    # Preserve the reference and its first failing minute for the execution record.
    return original


def _certify_minute(
    domain: UnifiedDomain, backup: FiniteBackup, box: DeviceBox, k: int, command: TubeCommand,
    storage: tuple[bool, ...], repair: bool, *, recover_checkpoint: bool = False,
) -> tuple[TubeCommand, DeviceBox, bytes]:
    model = device_model_at(domain, k)
    following = device_model_at(domain, k + 1)
    forecast = path_forecast(domain, k)
    fractions = _STORAGE_FRACTIONS if repair and any(storage) else (1.0,)
    limits = domain.command_energy_schedule or backup

    def candidates() -> Iterator[TubeCommand]:
        for fraction in fractions:
            yield _storage_fraction(command, storage, fraction)
        if recover_checkpoint:
            centers = {p.storage_id: (p.low_mwh + p.high_mwh) / 2 for p in limits.checkpoints if p.minute == k + 1}
            if centers:
                yield adjust_energy_checkpoint(model, following, midpoint_state(box), command,
                                               {key: (value, value) for key, value in centers.items()})

    for candidate in candidates():
        try:
            transition = certify_device_transition(model, box, candidate)
            validate_device_box(following, transition.endpoint)
            # The path box includes both endpoints and the full minute's load envelope.
            network = unified_network_box(domain, transition.path, forecast, reusable=True)
            if not network.certified:
                raise ValueError(network.reason)
            limits.check_energy(k + 1, transition.endpoint)
            _check_terminal_tasks(domain, k + 1, transition.endpoint)
        except ValueError as exc:
            failure = exc
        else:
            return candidate, transition.endpoint, network.model_dump_json().encode()
    end = len(backup.commands)
    raise ValueError(f"至第 {end} 分钟末的备用方案未获证，第 {k + 1} 分钟校核失败（{failure}）") from failure


def protect_command_deadlines(
    domain: UnifiedDomain, witness: PQPlanningWitness | None, bounds: dict[int, dict[str, tuple[float, float]]],
) -> UnifiedDomain:
    """Freeze a fallback before accepting any override of a scheduled energy task."""
    if domain.command_energy_schedule is not None:
        return domain
    points = [StorageEnergyCheckpoint(key, minute, low, high)
              for minute, devices in sorted(bounds.items()) for key, (low, high) in devices.items()]
    if domain.finite_backup is not None:
        points.extend(domain.finite_backup.checkpoints)
    points.extend(StorageEnergyCheckpoint(t.resource_id, t.deadline_step, t.energy_mwh.low, t.energy_mwh.high)
                  for t in domain.energy_tasks if t.resource_id is not None)
    checkpoints = tuple(dict.fromkeys(points))
    end = max((p.minute for p in checkpoints), default=0)
    if not any(e.start_minute < end for e in domain.device_command_events):
        return domain
    if domain.finite_backup is not None:
        commands = domain.finite_backup.commands[:end]
    elif witness is not None:
        minutes = (c for t in range(witness.inputs.planning_steps) for c in witness.minute_commands(t))
        commands = tuple(islice(minutes, end))
    else:
        commands = (domain.terminal_command,) * end
    schedule = FiniteBackup(commands=commands, checkpoints=checkpoints)
    return domain.model_copy(update={"command_energy_schedule": schedule})


def certified_command_prefix(
    domain: UnifiedDomain, initial: DeviceBox, start: int, proposal: tuple[TubeCommand, ...],
) -> Iterator[tuple[TubeCommand, DeviceBox, bytes]]:
    schedule = domain.command_energy_schedule
    assert schedule is not None
    box = initial
    schedule.check_energy(start, box)
    storage = tuple(r.kind == "storage" for r in domain.devices.resources)
    for i, command in enumerate(proposal + schedule.commands[start + len(proposal):]):
        adopted, box, proof = _certify_minute(domain, schedule, box, start + i, command, storage, False,
                                             recover_checkpoint=i >= len(proposal))
        yield adopted, box, proof


def certify_finite_plan(
    domain: UnifiedDomain, initial: DeviceBox, start: int, proposal: tuple[TubeCommand, ...],
    *, repair_reference: bool = False,
) -> UnifiedPlanCertificate:
    backup = domain.finite_backup
    assert backup is not None
    end = len(backup.commands)
    if end != len(domain.forecasts) or not 0 <= start <= start + len(proposal) <= end:
        raise ValueError("finite backup does not cover the requested command interval")
    commands = proposal + backup.commands[start + len(proposal):]
    box = initial
    validate_device_box(device_model_at(domain, start), box)
    (domain.command_energy_schedule or backup).check_energy(start, box)
    digest = sha256()
    adopted = []
    storage = tuple(r.kind == "storage" for r in domain.devices.resources)
    for k, command in enumerate(commands, start):
        # While constructing a standby schedule a boundary may bind at one
        # minute only. Preserve the earlier certified states and retry locally.
        candidate, box, proof = _certify_minute(
            domain, backup, box, k, command, storage, repair_reference and k >= start + len(proposal),
            recover_checkpoint=domain.command_energy_schedule is not None and k >= start + len(proposal),
        )
        adopted.append(candidate)
        digest.update(proof)

    continuation = None
    if domain.energy_task is not None:
        _check_terminal_tasks(domain, end, box)
        if domain.energy_task.deadline_step != end:
            raise ValueError("期末电量任务期限与有限时段不一致")
        continuation = TaskContinuation(
            task=domain.energy_task, recovery_start_step=end, tubes=(box,),
            deadline_energy_mwh=domain.energy_task.interval(box),
            additional_deadline_energy_mwh={t.resource_id: t.interval(box) for t in domain.additional_energy_tasks
                                            if t.resource_id is not None},
        )
    return UnifiedPlanCertificate(
        start_step=start, initial=initial, commands=tuple(adopted), terminal=box,
        network_proof_digest=digest.hexdigest(), task_continuation=continuation,
    )


def _check_terminal_tasks(domain: UnifiedDomain, minute: int, box: DeviceBox) -> None:
    for task in domain.energy_tasks:
        if task.deadline_step == minute:
            energy = task.interval(box)
            if not (task.energy_mwh.low <= energy.low <= energy.high <= task.energy_mwh.high):
                raise ValueError(f"有限时段备用方案未能保证原期限电量任务 {task.task_id}")
