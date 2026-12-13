"""Certify an executable command suffix up to the selected simulation boundary."""

from collections.abc import Iterator
from fractions import Fraction
from hashlib import sha256
from itertools import islice

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.control.api import (
    adjust_energy_checkpoint,
    approach_device_command,
    held_energy_return_commands,
)
from oilfield_energy.modules.dispatch.contracts import PQPlanningWitness, StorageEnergyCheckpoint
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    ACPathCertificate,
    PowerInterval,
)
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    midpoint_state,
    point_box,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    DeviceState,
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)

from .contracts_tasks import TaskContinuation
from .contracts_unified import FiniteBackup, UnifiedDomain, UnifiedPlanCertificate
from .load_dynamics import finite_path_forecast
from .network import (
    device_model_at,
    finite_transition_network_box,
    require_finite_path_boundaries,
)

_STORAGE_FRACTIONS = (1.0, 0.99, 0.9, 0.75, 0.5, 0.25, 0.0)


def _storage_fraction(
    command: TubeCommand, storage: tuple[bool, ...], fraction: float
) -> TubeCommand:
    if fraction == 1.0:
        return command
    return command.model_copy(
        update={
            "p_mw": tuple(
                p * fraction if pcs else p for p, pcs in zip(command.p_mw, storage, strict=True)
            ),
        }
    )


def select_finite_backup(
    domain: UnifiedDomain,
    initial: DeviceState,
    witness: PQPlanningWitness,
    checkpoints: tuple[StorageEnergyCheckpoint, ...],
) -> UnifiedDomain:
    commands = tuple(
        c for t in range(witness.inputs.planning_steps) for c in witness.minute_commands(t)
    )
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
            trial = original.model_copy(
                update={"finite_backup": candidate.model_copy(update={"commands": adjusted})}
            )
        try:
            plan = certify_finite_plan(trial, point_box(initial), 0, (), repair_reference=True)
        except ValueError:
            continue
        return original.model_copy(
            update={"finite_backup": candidate.model_copy(update={"commands": plan.commands})}
        )
    # Preserve the reference and its first failing minute for the execution record.
    return original


def certify_finite_minute(
    domain: UnifiedDomain,
    backup: FiniteBackup,
    box: DeviceBox,
    k: int,
    command: TubeCommand,
    storage: tuple[bool, ...],
    repair: bool,
    *,
    recover_checkpoint: bool = False,
    pace: bool = False,
) -> tuple[TubeCommand, DeviceBox, ACBoxCertificate | ACPathCertificate]:
    """Check device response, continuous AC limits and the inventory at the next boundary."""
    model = device_model_at(domain, k)
    following = device_model_at(domain, k + 1)
    forecast = finite_path_forecast(domain, k)
    fractions = _STORAGE_FRACTIONS if repair and any(storage) else (1.0,)
    limits = domain.command_energy_schedule or backup

    def candidates() -> Iterator[TubeCommand]:
        if pace:
            state = midpoint_state(box)
            if not isinstance(state, MultiDeviceState):
                raise ValueError("paced finite return requires identified storage")
            desired = command
            if domain.research.finite_energy_return_schedule == "minute_energy":
                next_energy = _paced_energy_targets(domain, state, k)
                desired = adjust_energy_checkpoint(model, following, state, command, next_energy)
            yield desired
            projected = _renewable_return(model, following, state, desired)
            if projected != desired:
                yield projected
            return
        for fraction in fractions:
            yield _storage_fraction(command, storage, fraction)
        if recover_checkpoint:
            centers = {
                p.storage_id: (p.low_mwh + p.high_mwh) / 2
                for p in limits.checkpoints
                if p.minute == k + 1
            }
            if centers:
                yield adjust_energy_checkpoint(
                    model,
                    following,
                    midpoint_state(box),
                    command,
                    {key: (value, value) for key, value in centers.items()},
                )

    failure: ValueError | None = None
    for candidate in candidates():
        try:
            transition = certify_device_transition(model, box, candidate)
            validate_device_box(following, transition.endpoint)
            # The path box includes both endpoints and the full minute's load envelope.
            network = finite_transition_network_box(domain, transition, forecast, reusable=True)
            if not network.certified:
                raise ValueError(network.reason)
            require_finite_path_boundaries(
                domain, k, box, transition.endpoint, network, backup.required_receiving_branches,
            )
            limits.check_energy(k + 1, transition.endpoint)
            _check_terminal_tasks(domain, k + 1, transition.endpoint)
        except ValueError as exc:
            failure = exc
        else:
            return candidate, transition.endpoint, network
    assert failure is not None  # The original command is always the first candidate.
    end = len(backup.commands)
    raise ValueError(
        f"至第 {end} 分钟末的备用方案未获证，第 {k + 1} 分钟校核失败（{failure}）"
    ) from failure


def _paced_energy_targets(
    domain: UnifiedDomain,
    state: MultiDeviceState,
    minute: int,
) -> dict[str, tuple[float, float]]:
    targets: dict[str, tuple[float, float]] = {}
    for task in sorted(domain.energy_tasks, key=lambda task: task.deadline_step):
        key = task.resource_id
        if key is None or key in targets or task.deadline_step <= minute:
            continue
        target = (task.energy_mwh.low + task.energy_mwh.high) / 2
        energy = state.storage_energy_mwh[key]
        next_energy = energy + (target - energy) / (task.deadline_step - minute)
        targets[key] = (next_energy, next_energy)
    return targets


def _renewable_return(
    model: DeviceModel,
    following: DeviceModel,
    state: MultiDeviceState,
    desired: TubeCommand,
) -> TubeCommand:
    """Limit renewable return movement while retaining the candidate storage and Q commands."""
    projected = approach_device_command(model, state, desired, next_model=following)
    return desired.model_copy(
        update={
            "p_mw": tuple(
                new if resource.kind in ("wind", "pv") else old
                for resource, new, old in zip(
                    model.resources, projected.p_mw, desired.p_mw, strict=True
                )
            )
        }
    )


def protect_command_deadlines(
    domain: UnifiedDomain,
    witness: PQPlanningWitness | None,
    bounds: dict[int, dict[str, tuple[float, float]]],
) -> UnifiedDomain:
    """Freeze a fallback before accepting any override of a scheduled energy task."""
    if domain.command_energy_schedule is not None:
        return domain
    points = [
        StorageEnergyCheckpoint(key, minute, low, high)
        for minute, devices in sorted(bounds.items())
        for key, (low, high) in devices.items()
    ]
    if domain.finite_backup is not None:
        points.extend(domain.finite_backup.checkpoints)
    points.extend(
        StorageEnergyCheckpoint(t.resource_id, t.deadline_step, t.energy_mwh.low, t.energy_mwh.high)
        for t in domain.energy_tasks
        if t.resource_id is not None
    )
    checkpoints = tuple(dict.fromkeys(points))
    end = max((p.minute for p in checkpoints), default=0)
    if not any(e.start_minute < end for e in domain.device_command_events):
        return domain
    if domain.finite_backup is not None:
        commands = domain.finite_backup.commands[:end]
    elif witness is not None:
        minutes = (
            c for t in range(witness.inputs.planning_steps) for c in witness.minute_commands(t)
        )
        commands = tuple(islice(minutes, end))
    else:
        commands = (domain.terminal_command,) * end
    schedule = FiniteBackup(commands=commands, checkpoints=checkpoints)
    return domain.model_copy(update={"command_energy_schedule": schedule})


def certified_command_prefix(
    domain: UnifiedDomain,
    initial: DeviceBox,
    start: int,
    proposal: tuple[TubeCommand, ...],
) -> Iterator[tuple[TubeCommand, DeviceBox, bytes]]:
    schedule = domain.command_energy_schedule
    assert schedule is not None
    box = initial
    schedule.check_energy(start, box)
    storage = tuple(r.kind == "storage" for r in domain.devices.resources)
    for i, command in enumerate(proposal + schedule.commands[start + len(proposal) :]):
        adopted, box, proof = certify_finite_minute(
            domain,
            schedule,
            box,
            start + i,
            command,
            storage,
            False,
            recover_checkpoint=i >= len(proposal),
        )
        yield adopted, box, proof.model_dump_json().encode()


def certify_finite_plan(
    domain: UnifiedDomain,
    initial: DeviceBox,
    start: int,
    proposal: tuple[TubeCommand, ...],
    *,
    repair_reference: bool = False,
) -> UnifiedPlanCertificate:
    plan, _ = _certify_finite_plan(
        domain, initial, start, proposal, repair_reference=repair_reference
    )
    return plan


def certified_finite_purchase(domain: UnifiedDomain, initial: DeviceBox) -> PowerInterval:
    """Bound gross PCC purchase over every minute of a certified finite backup in MWh."""
    _, purchase = _certify_finite_plan(domain, initial, 0, (), bound_purchase=True)
    assert purchase is not None
    return purchase


def _certify_finite_plan(
    domain: UnifiedDomain,
    initial: DeviceBox,
    start: int,
    proposal: tuple[TubeCommand, ...],
    *,
    repair_reference: bool = False,
    bound_purchase: bool = False,
) -> tuple[UnifiedPlanCertificate, PowerInterval | None]:
    backup = domain.finite_backup
    assert backup is not None
    end = len(backup.commands)
    if end != len(domain.forecasts) or not 0 <= start <= start + len(proposal) <= end:
        raise ValueError("finite backup does not cover the requested command interval")
    commands = proposal + backup.commands[start + len(proposal) :]
    validate_device_box(device_model_at(domain, start), initial)
    (domain.command_energy_schedule or backup).check_energy(start, initial)
    storage = tuple(r.kind == "storage" for r in domain.devices.resources)
    suffix_start = start + len(proposal)

    def certify_commands(
        *, pace: bool
    ) -> tuple[DeviceBox, tuple[TubeCommand, ...], str, PowerInterval | None]:
        box = initial
        digest = sha256()
        adopted: list[TubeCommand] = []
        held: tuple[TubeCommand, ...] = ()
        purchase_low = purchase_high = Fraction(0)
        for k, command in enumerate(commands, start):
            suffix = k >= suffix_start
            if (
                pace
                and k == suffix_start
                and isinstance(domain.devices, MultiDeviceModel)
                and domain.research.finite_energy_return_schedule == "held_power"
            ):
                state = midpoint_state(box)
                if not isinstance(state, MultiDeviceState):
                    raise ValueError("held finite return requires identified storage")
                held = held_energy_return_commands(
                    domain.devices,
                    state,
                    commands[k - start :],
                    {
                        task.resource_id: task.energy_mwh
                        for task in domain.energy_tasks
                        if task.resource_id is not None
                    },
                )
            if held:
                command = held[k - suffix_start]
            candidate, box, proof = certify_finite_minute(
                domain,
                backup,
                box,
                k,
                command,
                storage,
                repair_reference and suffix,
                recover_checkpoint=domain.command_energy_schedule is not None and suffix,
                pace=pace and suffix,
            )
            adopted.append(candidate)
            digest.update(proof.model_dump_json().encode())
            if bound_purchase:
                pcc = proof.pcc_p_mw
                if pcc is None:
                    raise ValueError("finite backup has no certified PCC purchase interval")
                purchase_low += max(Fraction(0), Fraction(pcc.low))
                purchase_high += max(Fraction(0), Fraction(pcc.high))
        purchase = (
            PowerInterval(low=lower(purchase_low / 60), high=upper(purchase_high / 60))
            if bound_purchase
            else None
        )
        return box, tuple(adopted), digest.hexdigest(), purchase

    try:
        box, adopted, digest, purchase = certify_commands(pace=False)
    except ValueError:
        if not (
            domain.research.pace_finite_energy_return
            and not repair_reference
            and 0 < suffix_start < end
            and domain.energy_tasks
        ):
            raise
        box, adopted, digest, purchase = certify_commands(pace=True)

    continuation = None
    if domain.energy_task is not None:
        _check_terminal_tasks(domain, end, box)
        if domain.energy_task.deadline_step != end:
            raise ValueError("期末电量任务期限与有限时段不一致")
        continuation = TaskContinuation(
            task=domain.energy_task,
            recovery_start_step=end,
            tubes=(box,),
            deadline_energy_mwh=domain.energy_task.interval(box),
            additional_deadline_energy_mwh={
                t.resource_id: t.interval(box)
                for t in domain.additional_energy_tasks
                if t.resource_id is not None
            },
        )
    plan = UnifiedPlanCertificate(
        start_step=start,
        initial=initial,
        commands=adopted,
        terminal=box,
        network_proof_digest=digest,
        task_continuation=continuation,
    )
    return plan, purchase


def _check_terminal_tasks(domain: UnifiedDomain, minute: int, box: DeviceBox) -> None:
    for task in domain.energy_tasks:
        if task.deadline_step == minute:
            energy = task.interval(box)
            if not (task.energy_mwh.low <= energy.low <= energy.high <= task.energy_mwh.high):
                raise ValueError(f"有限时段备用方案未能保证原期限电量任务 {task.task_id}")
