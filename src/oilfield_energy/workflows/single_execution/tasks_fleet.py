"""Construct a shared, AC-certified continuation for simultaneous PCS deadlines."""

from collections.abc import Callable
from hashlib import sha256

from oilfield_energy.modules.control.api import energy_return_command
from oilfield_energy.modules.control.contracts import EnergyReturnPolicy
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    midpoint_state,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import DeviceBox

from .contracts_tasks import TaskContinuation
from .contracts_unified import UnifiedDomain, UnifiedPlanCertificate
from .load_dynamics import path_forecast
from .network import device_model_at, unified_network_box


def complete_fleet_tasks(
    domain: UnifiedDomain,
    plan: UnifiedPlanCertificate,
    certify_tail: Callable[[UnifiedDomain, DeviceBox, int], UnifiedPlanCertificate],
) -> UnifiedPlanCertificate:
    tasks = domain.energy_tasks
    task_devices = tuple((key, task) for task in tasks if (key := task.resource_id) is not None)
    if not tasks or len(task_devices) != len(tasks):
        raise ValueError("fleet energy deadlines require identified storage devices")
    primary = tasks[0]
    deadline = primary.deadline_step
    k = plan.start_step
    if k > deadline:
        raise ValueError("cannot certify a past fleet energy deadline")
    box = plan.initial
    commands = list(plan.commands)
    # A safety tail may extend beyond the deadline. Use the state *at* the deadline.
    for command in commands[: deadline - k]:
        box = certify_device_transition(
            device_model_at(domain, k), box, command
        ).endpoint
        k += 1
    start, recovery_source = k, box
    digest = sha256(plan.network_proof_digest.encode())
    positions = {r.resource_id: i for i, r in enumerate(domain.devices.resources)}

    def satisfied() -> bool:
        return all(
            t.energy_mwh.low <= t.interval(box).low
            and t.interval(box).high <= t.energy_mwh.high
            for t in tasks
        )

    # Once the existing tail ends, all PCS have stopped. Additional commands
    # use a common clock and a single simultaneous network/device certificate.
    while k < deadline and not (
        satisfied()
        and all(
            box.p_mw[positions[key]].low
            == box.p_mw[positions[key]].high
            == 0
            for key, _ in task_devices
        )
    ):
        model = device_model_at(domain, k)
        state = midpoint_state(box)
        reason = "no joint energy-return command certified"
        for fraction in (1.0, 0.5, 0.25, 0.125, 0.0625):
            command = domain.terminal_command
            for key, task in task_devices:
                r = model.resources[positions[key]]
                bounds = task.interval(box)
                policy = EnergyReturnPolicy(
                    base=command,
                    target_mwh=(task.energy_mwh.low + task.energy_mwh.high) / 2,
                    charge_limit_mw=fraction * min(-r.p.low, r.ramp_p_mw / 2),
                    discharge_limit_mw=fraction * min(r.p.high, r.ramp_p_mw / 2),
                    brake=task.energy_mwh.low <= bounds.low
                    and bounds.high <= task.energy_mwh.high,
                )
                command = energy_return_command(model, state, policy, resource_id=key)
            try:
                transition = certify_device_transition(model, box, command)
                validate_device_box(device_model_at(domain, k + 1), transition.endpoint)
                network = unified_network_box(
                    domain, transition.path, path_forecast(domain, k), reusable=True
                )
                if not network.certified or transition.endpoint == box:
                    raise ValueError(network.reason or reason)
            except ValueError as error:
                reason = str(error)
                continue
            break
        else:
            raise ValueError(reason)
        commands.append(command)
        digest.update(network.model_dump_json().encode())
        box = transition.endpoint
        k += 1
    if not satisfied():
        raise ValueError("joint energy continuation misses the declared deadline")
    at_deadline = box
    terminal = plan.terminal
    if len(commands) > len(plan.commands):
        # Continue from the achieved energy box to a certified invariant hold.
        tail = certify_tail(
            domain.model_copy(
                update={"energy_task": None, "additional_energy_tasks": ()}
            ),
            box,
            k,
        )
        commands.extend(tail.commands)
        terminal = tail.terminal
        digest.update(tail.network_proof_digest.encode())
    continuation = TaskContinuation(
        task=primary,
        recovery_start_step=start,
        tubes=(recovery_source,),
        deadline_energy_mwh=primary.interval(at_deadline),
        additional_deadline_energy_mwh={
            key: task.interval(at_deadline) for key, task in task_devices[1:]
        },
    )
    return plan.model_copy(
        update={
            "commands": tuple(commands),
            "terminal": terminal,
            "network_proof_digest": digest.hexdigest(),
            "task_continuation": continuation,
        }
    )
