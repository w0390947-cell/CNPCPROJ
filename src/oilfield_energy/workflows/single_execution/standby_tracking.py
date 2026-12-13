"""Test whether a safe standby allocation can carry an internal PCC commitment."""

from hashlib import sha256
from typing import Literal

from oilfield_energy.modules.control.api import approach_backup_command
from oilfield_energy.modules.control.contracts import BalancePolicy
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    midpoint_state,
    point_box,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceState,
    TubeCommand,
    TubeResource,
)

from .allocation import allocate_goal
from .certificates import certify_unified_plan
from .contracts_unified import (
    TargetTrackingCertificate,
    UnifiedDomain,
    UnifiedPlanCertificate,
)
from .load_dynamics import endpoint_forecast, path_forecast
from .network import (
    device_model_at,
    forecast_at,
    standby_transition_network_box,
    unified_network_box,
)
from .tracking_endpoint import reference_losses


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

        def load_bounds(axis: Literal["p_mw", "q_mvar"]) -> tuple[float, float]:
            intervals = [tuple(b.p_mw if axis == "p_mw" else b.q_mvar for b in f.loads) for f in forecast]
            lower = min(sum(b.low for b in row) for row in intervals)
            upper = max(sum(b.high for b in row) for row in intervals)
            return lower, upper

        p_low, p_high = load_bounds("p_mw")
        q_low, q_high = load_bounds("q_mvar")
        demand_p = (p_low + p_high) / 2 + loss_p - requested[0]
        demand_q = (q_low + q_high) / 2 + loss_q - requested[1]
        projected = allocate_goal(
            domain.devices.model_copy(update={"resources": resources}),
            stopped, (demand_p, demand_q), (None, None), True,
        )
        goals.insert(0, projected)
        if domain.research.project_standby_exchange and allow_alternate:
            # Use renewable headroom for the additional standby candidate. Keep
            # PCS power at zero so stationary import does not consume the energy task.
            supplies: list[TubeResource] = []
            opening = domain.opening_renewable_availability if start == 0 else {}
            for resource in resources:
                limit = resource.p
                if resource.kind == "storage":
                    limit = PowerInterval(low=0, high=0)
                elif (bound := opening.get(resource.resource_id)) is not None:
                    limit = PowerInterval(low=limit.low, high=min(limit.high, bound.end_mw))
                supplies.append(resource.model_copy(update={"p": limit}))
            p_reg = next((i for i, r in enumerate(supplies) if r.p.high > r.p.low), None)
            q_reg = next((i for i, r in enumerate(supplies) if r.q.high > r.q.low), None)
            supplier_model = domain.devices.model_copy(update={"resources": tuple(supplies)})
            firm_dispatch = p_low - domain.network.pcc_min_mw
            # The second candidate leaves room for the forecast's full demand
            # excursion, including the next period at the rolling boundary.
            reserves = (firm_dispatch, firm_dispatch - (p_high - p_low))
            goals[:0] = [allocate_goal(supplier_model, stopped, (min(demand_p, ceiling), demand_q),
                                       (p_reg, q_reg), True) for ceiling in reserves]
    for goal in (fixed_goal,) if fixed_goal is not None else dict.fromkeys(goals):
        box = initial
        tubes: list[DeviceBox] = [box]
        policies: list[BalancePolicy] = []
        powers: list[tuple[PowerInterval, PowerInterval]] = []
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
                path = standby_transition_network_box(domain, transition, path_forecast(domain, k))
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
            p_due, q_due = zip(*due, strict=True)
            centers = (
                (min(v.low for v in p_due) + max(v.high for v in p_due)) / 2,
                (min(v.low for v in q_due) + max(v.high for v in q_due)) / 2,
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
