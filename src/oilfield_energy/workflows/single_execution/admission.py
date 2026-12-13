"""Finite target search and economic selection under the common certificate."""

from math import acos, tan
from typing import Literal

from oilfield_energy.modules.dispatch.api import purchased_energy_choice
from oilfield_energy.modules.resources.api import (
    point_box,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceState,
    MultiDeviceModel,
    TubeCommand,
)

from .contracts_unified import TargetAdmission, UnifiedDomain, UnifiedPlanCertificate
from .economics import admitted_policy_economics
from .network import forecast_at
from .standby_tracking import standby_target
from .tracking import certify_tracking_target, total_load, tracking_goals


def _lower_purchase_targets(
    domain: UnifiedDomain, start: int, end: int, requested: tuple[float, float],
) -> tuple[tuple[float, float], ...]:
    # Use renewable headroom to place targets below a feasibility reference.
    # Device constraints, network losses and the energy task still govern admission.
    firm_net_demand = max(
        total_load(domain, k, False).high
        - sum(item.minimum_available_mw for item in forecast_at(domain, k).generation)
        for k in range(start, end)
    )
    bottom = max(domain.network.pcc_min_mw, firm_net_demand)
    gap = requested[0] - bottom
    if gap <= 0:
        return ()
    return tuple((bottom + fraction * gap, requested[1]) for fraction in (0.25, 0.3, 0.5))


def admit_tracking_target(
    domain: UnifiedDomain,
    state: DeviceState,
    start: int,
    end: int,
    requested: tuple[float, float],
    nominal: TubeCommand,
    origin: Literal["economic", "external", "retained"],
    previous_target: tuple[float, float] | None,
    previous_deadline: int,
    *,
    require_task: bool = True,
) -> TargetAdmission:
    """Search explicit nearby internal targets; never rewrite external targets."""
    targets = [requested]
    if (
        origin == "economic"
        and domain.network.pcc_min_mw <= requested[0] <= domain.network.pcc_max_mw
    ):
        if (
            domain.economic_objective == "purchased_energy"
            and domain.research.pace_finite_energy_return
            and domain.finite_backup is not None
            and domain.energy_tasks
        ):
            targets.extend(_lower_purchase_targets(domain, start, end, requested))
        goal, _, q_reg = tracking_goals(domain, start, end, nominal)
        other_q = sum(q for i, q in enumerate(goal.q_mvar) if i != q_reg)
        q_reference = (
            domain.devices.resources[q_reg].q.high
            * domain.research.reactive_regulator_reference_fraction
            if q_reg is not None
            else 0.0
        )
        q = max(
            requested[1],
            max(total_load(domain, k, True).high for k in range(start, end))
            - other_q
            - q_reference
            + 0.04,
        )
        renewable_p = sum(
            p
            for p, r in zip(goal.p_mw, domain.devices.resources, strict=True)
            if r.kind in ("wind", "pv")
        )
        hints = (
            max(total_load(domain, k, False).high for k in range(start, end))
            - renewable_p
            + 0.07,
            min(total_load(domain, k, False).low for k in range(start, end))
            - renewable_p
            - 0.03,
        )
        task = domain.energy_task
        if task is not None and start < task.deadline_step:
            power = 0.0
            hours = (task.deadline_step - start) * domain.devices.step_minutes / 60
            for t in domain.energy_tasks:
                storage = next(r for r in domain.devices.resources if r.kind == "storage" and
                               t.resource_id in (None, r.resource_id))
                error = t.measured_energy(state) - (t.energy_mwh.low + t.energy_mwh.high) / 2
                converter = (next(s for s in domain.devices.storages if s.resource_id == storage.resource_id)
                             if isinstance(domain.devices, MultiDeviceModel) else domain.devices)
                movement = error * converter.eta_discharge / hours if error >= 0 else error / converter.eta_charge / hours
                power += min(storage.p.high, max(storage.p.low, movement))
            demand = sum(
                (total_load(domain, k, False).low + total_load(domain, k, False).high)
                / 2
                for k in range(start, end)
            ) / (end - start)
            p = demand - renewable_p - power + 0.025
            if domain.network.pcc_min_mw <= p <= domain.network.pcc_max_mw:
                targets.extend(
                    candidate
                    for candidate in ((p, requested[1]), (p, q))
                    if candidate not in targets
                )
        for p in ((hints[0] + hints[1]) / 2, *hints):
            if domain.network.pcc_min_mw <= p <= domain.network.pcc_max_mw:
                targets.extend(
                    candidate
                    for candidate in ((p, requested[1]), (p, q))
                    if candidate not in targets
                )
        for shift in (
            0,
            0.15,
            -0.15,
            0.3,
            -0.3,
            0.45,
            -0.45,
            0.6,
            -0.6,
            0.75,
            -0.75,
            1,
            -1,
            1.5,
            -1.5,
            2,
            -2,
            3,
            -3,
        ):
            p = requested[0] + shift
            if domain.network.enforce_power_factor and domain.network.pf_min < 1:
                p = max(p, abs(q) / tan(acos(domain.network.pf_min)) + 0.02)
            if domain.network.pcc_min_mw <= p <= domain.network.pcc_max_mw:
                for candidate in ((p, requested[1]), (p, q)):
                    if candidate not in targets:
                        targets.append(candidate)
    attempted: list[tuple[float, float]] = []
    costs: list[float | None] = []
    purchases: list[float | None] = []
    energy_first = domain.economic_objective == "purchased_energy"
    rank_standby = energy_first and domain.research.project_standby_exchange and origin == "economic"
    outcomes: list[Literal["certified", "construction_unproven"]] = []
    reasons: list[str] = []
    candidates: list[tuple[int, UnifiedPlanCertificate]] = []
    standby = None
    reason = "target admission did not obtain a robust witness"
    for target in targets:
        if target in attempted:
            continue
        attempted.append(target)
        deadline = (
            previous_deadline
            if target == previous_target
            else start + domain.response_steps
        )
        try:
            plan = certify_tracking_target(
                domain,
                point_box(state),
                start,
                end,
                deadline,
                target,
                nominal,
                require_task=require_task,
            )
            cost, purchased = admitted_policy_economics(domain, plan)
        except ValueError as exc:
            reason = str(exc)
            costs.append(None)
            purchases.append(None)
            outcomes.append("construction_unproven")
            reasons.append(reason)
            if target == requested and isinstance(domain.devices, MultiDeviceModel):
                standby = standby_target(domain, state, start, end, requested, nominal,
                                         previous_target, previous_deadline, require_task, allow_alternate=origin == "economic")
            if standby is not None:
                tracking = standby.tracking
                assert tracking is not None
                pair = (tracking.target_p_mw, tracking.target_q_mvar)
                if rank_standby or pair == target or target == targets[-1] or domain.additional_energy_tasks:
                    cost, purchased = admitted_policy_economics(domain, standby)
                    if pair in attempted:
                        index = attempted.index(pair)
                        costs[index], outcomes[index], reasons[index] = cost, "certified", ""
                        purchases[index] = purchased
                    else:
                        index = len(attempted)
                        attempted.append(pair)
                        costs.append(cost)
                        purchases.append(purchased)
                        outcomes.append("certified")
                        reasons.append("")
                    candidates.append((index, standby))
                    if not rank_standby or len(candidates) >= domain.research.certified_economic_candidates:
                        break
                    standby = None
        else:
            costs.append(cost)
            purchases.append(purchased)
            outcomes.append("certified")
            reasons.append("")
            candidates.append((len(attempted) - 1, plan))
            if (
                (target == requested and not energy_first)
                or domain.economic_rates is None
                or len(candidates) >= domain.research.certified_economic_candidates
            ):
                break
    selected, plan = None, None
    if candidates:
        scored = [(purchase, costs[i] or 0.0, i)
                  for i, _ in candidates if (purchase := purchases[i]) is not None]
        if energy_first and scored:
            selected = purchased_energy_choice(scored)
            plan = dict(candidates)[selected]
        else:
            selected, plan = min(candidates, key=lambda item: costs[item[0]] or 0.0)
    return TargetAdmission(
        start_step=start,
        end_step=end,
        origin=origin,
        requested_p_mw=requested[0],
        requested_q_mvar=requested[1],
        nominal=nominal,
        attempted_targets=tuple(attempted),
        plan=plan,
        selected_candidate=selected,
        reason=reason if plan is None else "",
        candidate_economic_costs_cny=tuple(costs),
        candidate_purchased_mwh=tuple(purchases) if energy_first else (),
        candidate_outcomes=tuple(outcomes),
        candidate_reasons=tuple(reasons),
        selection_rule="purchased_energy_then_cost" if energy_first else "original_target_then_intervention_then_cost",
    )
