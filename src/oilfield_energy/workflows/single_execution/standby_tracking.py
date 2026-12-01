"""Test whether a safe standby allocation can carry an internal PCC commitment."""

from hashlib import sha256

from oilfield_energy.modules.control.api import approach_backup_command
from oilfield_energy.modules.control.contracts import BalancePolicy
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    midpoint_state,
    point_box,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import DeviceState, TubeCommand

from .certificates import certify_unified_plan
from .contracts_unified import (
    TargetTrackingCertificate,
    UnifiedDomain,
    UnifiedPlanCertificate,
)
from .allocation import allocate_goal
from .tracking_endpoint import reference_losses
from .load_dynamics import endpoint_forecast, path_forecast
from .network import device_model_at, forecast_at, unified_network_box


def standby_target(
    domain: UnifiedDomain,
    state: DeviceState,
    start: int,
    end: int,
    requested: tuple[float, float],
    nominal: TubeCommand,
    previous: tuple[float, float] | None,
    previous_deadline: int,
    require_task: bool,
    *,
    fixed_goal: TubeCommand | None = None,
    allow_alternate: bool = False,
) -> UnifiedPlanCertificate | None:
    """Choose a target only after checking the whole standby prefix and its safe tail."""
    initial = point_box(state)
    stopped = TubeCommand(
        p_mw=tuple(
            0.0 if r.kind == "storage" else p
            for r, p in zip(domain.devices.resources, state.p_mw, strict=True)
        ),
        q_mvar=state.q_mvar,
    )
    target_ids = {task.resource_id for task in domain.energy_tasks}
    economic_hold = nominal.model_copy(
        update={
            "p_mw": tuple(
                0.0 if r.kind == "storage" and r.resource_id in target_ids else p
                for r, p in zip(domain.devices.resources, nominal.p_mw, strict=True)
            )
        }
    )
    goals = [economic_hold, stopped, domain.terminal_command]
    if fixed_goal is None and domain.devices.resources:
        models = [device_model_at(domain, k) for k in range(start, end + 1)]
        resources = tuple(
            r.model_copy(
                update={
                    "p": r.p.model_copy(
                        update={"high": min(m.resources[i].p.high for m in models)}
                    )
                }
            )
            for i, r in enumerate(domain.devices.resources)
        )
        loss_p, loss_q = reference_losses(domain, initial, forecast_at(domain, start))
        forecast = [forecast_at(domain, k) for k in range(start, end + 1)]

        def load_midpoint(axis):
            lower = min(sum(getattr(b, axis).low for b in f.loads) for f in forecast)
            upper = max(sum(getattr(b, axis).high for b in f.loads) for f in forecast)
            return (lower + upper) / 2

        projected = allocate_goal(
            domain.devices.model_copy(update={"resources": resources}),
            stopped,
            (
                load_midpoint("p_mw") + loss_p - requested[0],
                load_midpoint("q_mvar") + loss_q - requested[1],
            ),
            (0, 0),
            True,
        )
        goals.insert(0, projected)
    for goal in (fixed_goal,) if fixed_goal is not None else dict.fromkeys(goals):
        box = initial
        tubes, policies, powers = [box], [], []
        digest = sha256()
        try:
            for k in range(start, end):
                model, following = (
                    device_model_at(domain, k),
                    device_model_at(domain, k + 1),
                )
                command = approach_backup_command(
                    model, midpoint_state(box), goal, next_model=following
                )
                transition = certify_device_transition(model, box, command)
                box = transition.endpoint
                validate_device_box(following, box)
                if domain.protected_energy_schedule is not None:
                    domain.protected_energy_schedule.check_energy(k + 1, box)
                path = unified_network_box(
                    domain, transition.path, path_forecast(domain, k)
                )
                endpoint = unified_network_box(
                    domain, box, endpoint_forecast(domain, k, forecast_at(domain, k))
                )
                if (
                    not path.certified
                    or not endpoint.certified
                    or endpoint.pcc_p_mw is None
                    or endpoint.pcc_q_mvar is None
                ):
                    break
                powers.append((endpoint.pcc_p_mw, endpoint.pcc_q_mvar))
                digest.update(path.model_dump_json().encode())
                tubes.append(box)
                policies.append(BalancePolicy(base=command))
            if len(policies) != end - start:
                continue
            deadline = (
                previous_deadline
                if fixed_goal is not None
                or not allow_alternate
                and requested == previous
                else start + domain.response_steps
            )
            due = powers[max(0, deadline - start - 1) :]
            if not due:
                continue
            # Every enclosure after the response deadline must fit the SAME target band.
            axes = tuple(zip(*due, strict=True))
            centers = tuple(
                (min(v.low for v in axis) + max(v.high for v in axis)) / 2
                for axis in axes
            )
            for target in (requested, centers) if allow_alternate else (requested,):
                due_at = previous_deadline if target == previous else deadline
                if not all(
                    max(abs(v.low - value), abs(v.high - value)) <= band
                    for pair in powers[max(0, due_at - start - 1) :]
                    for v, value, band in zip(
                        pair,
                        target,
                        (domain.p_band_mw, domain.q_band_mvar),
                        strict=True,
                    )
                ):
                    continue
                tail = certify_unified_plan(domain, box, end, require_task=require_task)
                digest.update(tail.network_proof_digest.encode())
                tracking = TargetTrackingCertificate(
                    standby_goal=goal,
                    nominal=nominal,
                    target_p_mw=target[0],
                    target_q_mvar=target[1],
                    deadline_step=due_at,
                    guaranteed_until_step=end,
                    policies=tuple(policies),
                    tubes=tuple(tubes),
                    pcc_p_mw=tuple(
                        p[0] if start + i + 1 >= due_at else None
                        for i, p in enumerate(powers)
                    ),
                    pcc_q_mvar=tuple(
                        p[1] if start + i + 1 >= due_at else None
                        for i, p in enumerate(powers)
                    ),
                )
                return UnifiedPlanCertificate(
                    start_step=start,
                    initial=initial,
                    commands=tuple(p.base for p in policies) + tail.commands,
                    terminal=tail.terminal,
                    network_proof_digest=digest.hexdigest(),
                    tracking=tracking,
                    task_continuation=tail.task_continuation,
                    task_reason=tail.task_reason,
                )
        except ValueError:
            continue
    return None
