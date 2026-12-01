"""The single production orchestration; numerical and observation ports are injected."""

from collections.abc import Callable
from contextlib import nullcontext
from typing import Literal

from pydantic import JsonValue
from oilfield_energy.kernel.observability import ExecutionObserver
from oilfield_energy.modules.dispatch.contracts import PQPlanningWitness
from oilfield_energy.modules.studies.contracts import ExternalCycle

from oilfield_energy.modules.resources.contracts import (
    DeviceState,
)

from .admission import admit_tracking_target
from .certificates import ObservationOutsideForecast
from .finite_backup import protect_command_deadlines
from .contracts_unified import (
    RollingPlanningWindow,
    StoragePlanScope,
    cycle_tracking_status,
    window_admission_status,
    SingleEconomicProposal,
    SingleForecastEnvelope,
    TargetAdmission,
    UnifiedDomain,
    UnifiedExecution,
)
from .planning import validate_pq_proposal
from .rolling_window import RollingPlanner
from .tasks import assess_hard_task
from .unified import UnifiedSingleController
from .network import device_model_at
from oilfield_energy.modules.control.api import adjust_energy_checkpoint
from oilfield_energy.modules.resources.contracts import TubeCommand


def run_unified_feedback(
    domain: UnifiedDomain,
    initial: DeviceState,
    *,
    total_steps: int,
    update_steps: int,
    initial_target: tuple[float, float],
    observe: Callable[[int], SingleForecastEnvelope],
    propose: RollingPlanner | Callable[[int, DeviceState], SingleEconomicProposal],
    progress: Callable[[int], None] | None = None,
    live: Callable[[dict[str, JsonValue]], None] | None = None,
    external: Callable[[int], ExternalCycle] | None = None,
    trace: ExecutionObserver | None = None,
    sample_step_seconds: int | None = None,
    initial_failure: str = "",
    external_pcc_target: tuple[float, float] | None = None,
    energy_checkpoints: dict[int, dict[str, tuple[float, float]]] | None = None,
    reference_witness: PQPlanningWitness | None = None,
) -> UnifiedExecution:
    if domain.finite_backup is not None and len(domain.finite_backup.commands) != total_steps:
        raise ValueError("有限时段备用方案必须覆盖本次完整的仿真时段")
    if domain.device_command_events and not initial_failure:
        domain = protect_command_deadlines(domain, reference_witness, energy_checkpoints or {})
    controller: UnifiedSingleController | None = None
    proposals: list[SingleEconomicProposal] = []
    windows: list[RollingPlanningWindow] = []
    admissions: list[TargetAdmission] = []
    target = initial_target
    scheduled: tuple[TubeCommand, ...] = ()
    scheduled_start = 0
    if energy_checkpoints:
        domain = domain.model_copy(update={"storage_plan_scope": StoragePlanScope(
            last_deadline_minute=max(energy_checkpoints), external_pcc_target=external_pcc_target,
        )})
    starts = domain.planning_starts(total_steps, update_steps)
    execution_ends = dict(zip(starts, [*starts[1:], total_steps], strict=True))
    reason, failure = "", ""
    status: Literal["passed", "unproven", "assumption_violated"] = "unproven"
    if live:
        live(
            {
                "kind": "initial",
                "total": total_steps,
                "initial": initial.model_dump(mode="json"),
                "domain": domain.model_dump(mode="json"),
                "update_steps": update_steps,
                **({"configured_horizon_minutes": propose.configured_minutes} if isinstance(propose, RollingPlanner) else {}),
                "devices": domain.devices.model_dump(mode="json"),
                "network": domain.network.model_dump(mode="json"),
                "energy_task": domain.energy_task.model_dump(mode="json")
                if domain.energy_task
                else None,
                "p_band_mw": domain.p_band_mw,
                "q_band_mvar": domain.q_band_mvar,
            }
        )
    try:
        if initial_failure:
            raise ValueError(initial_failure)
        controller = UnifiedSingleController(domain, initial)
        for k in range(total_steps):
            observed = observe(k)
            changed = False
            target_plan = None
            target_retained = False
            admission = None
            if k in execution_ends:
                scheduled_start = k
                scheduled = ()
                window_end = min((k // update_steps + 1) * update_steps, total_steps)
                target_end, short = domain.automatic_window(k, total_steps, update_steps)
                storage_plan = domain.uses_storage_plan(k)
                if live:
                    live(
                        {
                            "kind": "phase",
                            "minute": k,
                            "message": "滚动经济规划与目标接纳",
                        }
                    )
                window = propose.window(k, controller.state, total_steps, update_steps) if isinstance(propose, RollingPlanner) else None
                if window is not None and domain.records_tracking_commitments:
                    window = window.model_copy(update={
                        "execution_end_minute": execution_ends[k],
                        "admission_note": (
                            "执行储能分钟计划，外部 PCC 目标未获接纳证书。" if storage_plan and external_pcc_target is not None else
                            "执行储能分钟计划，未建立 PCC 跟踪承诺。" if storage_plan else
                            "自动控制时段不足，未建立跟踪承诺。" if short else
                            "编排设备指令生效中。" if target_end == k else ""
                        ),
                    })
                if live and window is not None:
                    live({"kind": "planning_window", "window": window.model_dump(mode="json")})
                failure = ""
                try:
                    if trace is not None:
                        trace.handoff(
                            "feedback" if k else "execution", "rolling",
                            "cycle_feedback" if k else "initial_state", minute=k,
                        )
                    with trace.span("rolling", minute=k) if trace is not None else nullcontext():
                        if isinstance(propose, RollingPlanner):
                            assert window is not None
                            proposal = propose.obtain(window, controller.state)
                        else:
                            proposal = propose(k, controller.state)
                    if proposal.start_step != k or proposal.initial != controller.state:
                        raise ValueError(
                            "economic planner did not use the completed actual state"
                        )
                    validate_pq_proposal(domain, proposal)
                    proposals.append(proposal)
                    overlaps_command = any(
                        event.start_minute < window_end and k < event.end_minute
                        for event in domain.device_command_events
                    )
                    if (overlaps_command or short or storage_plan) and proposal.pq_witness is not None:
                        scheduled = proposal.pq_witness.minute_commands(0)
                    elif (overlaps_command or short) and proposal.result.status == "passed" and proposal.command is not None:
                        scheduled = (proposal.command,) * (window_end - k)
                    if short or target_end == k or storage_plan:
                        next_target = (proposal.target_p_mw, proposal.target_q_mvar)
                        changed, target = next_target != target, next_target
                    elif (
                        proposal.result.status == "passed"
                        and proposal.command is not None
                    ):
                        if trace is not None:
                            trace.handoff("rolling", "targets", "pq_candidate", minute=k)
                        with trace.span("targets", minute=k) if trace is not None else nullcontext():
                            admission = admit_tracking_target(
                                domain,
                                controller.state,
                                k,
                                target_end,
                                (proposal.target_p_mw, proposal.target_q_mvar),
                                proposal.command,
                                proposal.target_origin,
                                controller.target,
                                controller.deadline,
                                require_task=controller.task_required,
                            )
                        admissions.append(admission)
                        if admission.plan is not None:
                            target_plan = admission.plan
                            t = target_plan.tracking
                            assert t is not None
                            new_target = (t.target_p_mw, t.target_q_mvar)
                            changed, target = new_target != target, new_target
                        else:
                            failure = "target not certified: " + admission.reason
                    else:
                        failure = (
                            proposal.result.reason or "economic proposal unavailable"
                        )
                except (ValueError, RuntimeError, FloatingPointError) as exc:
                    failure = str(exc)
                if window is not None:
                    candidate = proposals[-1] if proposals and proposals[-1].start_step == k else None
                    available = candidate is not None and candidate.command is not None and candidate.result.status == "passed"
                    window = window.model_copy(update={
                        "status": "available" if available else "unavailable",
                        "reason": "" if available else (failure or "未取得可执行的经济计划"),
                    })
                    windows.append(window)
                    if live:
                        live({"kind": "planning_window", "window": window.model_dump(mode="json")})
                # An unavailable economic solve must not revoke a trackable
                # accepted target. Certify a new finite window for that exact
                # target and its original deadline, using the same policy law.
                old_tracking = controller.plans[-1].tracking
                if (
                    admission is None
                    and not storage_plan
                    and not short
                    and target_end > k
                    and controller.target is not None
                    and old_tracking is not None
                ):
                    if trace is not None:
                        trace.handoff("execution", "targets", "retained_policy", minute=k)
                    with trace.span("targets", minute=k) if trace is not None else nullcontext():
                        renewal = admit_tracking_target(
                            domain,
                            controller.state,
                            k,
                            target_end,
                            controller.target,
                            old_tracking.nominal,
                            "retained",
                            controller.target,
                            controller.deadline,
                            require_task=controller.task_required,
                        )
                    admissions.append(renewal)
                    if renewal.plan is not None:
                        target_plan, target_retained = renewal.plan, True
                    else:
                        failure += (
                            "; retained target renewal not certified: " + renewal.reason
                        )
            command = scheduled[k - scheduled_start] if scheduled else None
            bounds = (energy_checkpoints or {}).get(k + 1)
            if command is not None and bounds:
                command = adjust_energy_checkpoint(
                    device_model_at(domain, k), device_model_at(domain, k + 1), controller.state, command, bounds,
                )
            cycle_failure = failure
            if trace is not None:
                trace.handoff(
                    "targets" if target_plan is not None else "execution", "devices",
                    "target_policy" if target_plan is not None else "execution_inputs", minute=k,
                )
            with trace.span("devices", minute=k) if trace is not None else nullcontext():
                row = controller.advance(
                    observed,
                    context_id=domain.context_id,
                    target=target,
                    proposal=command,
                    proposal_failure=cycle_failure,
                    target_changed=changed,
                    target_plan=target_plan,
                    target_retained=target_retained,
                    external=external(k) if external else None,
                    sample_step_seconds=sample_step_seconds,
                    command_energy_bounds=bounds,
                )
            if live:
                tracking_certificate = controller.plans[row.plan_index].tracking
                cycle = row.cycle_evidence
                actual = (
                    row.simulation.network[-1]
                    if row.simulation and row.simulation.external
                    else None
                )
                live(
                    {
                        "kind": "cycle",
                        "minute": k + 1,
                        "row": row.model_dump(mode="json", exclude={"cycle_evidence"}),
                        "voltage": (
                            [
                                v.model_dump(mode="json")
                                for v in (
                                    actual.voltage_bounds_pu
                                    if actual is not None
                                    else cycle.endpoint_network.voltage_bounds
                                )
                            ]
                            if cycle and cycle.endpoint_network
                            else None
                        ),
                        "network_certified": not row.simulation.failure
                        if actual is not None
                        else cycle.endpoint_network.certified
                        if cycle and cycle.endpoint_network
                        else None,
                        "tracking_until": tracking_certificate.guaranteed_until_step
                        if tracking_certificate
                        else None,
                        "message": "设备执行与反馈",
                    }
                )
            if progress is not None:
                progress(k + 1)
            if controller.failure:
                raise ValueError(controller.failure)
        status = "passed"
    except (ValueError, RuntimeError, FloatingPointError) as exc:
        reason = str(exc)
        status = "assumption_violated" if (isinstance(exc, ObservationOutsideForecast) or
                                           controller is not None and controller.assumption_violated) else "unproven"
    rows = tuple(controller.steps) if controller else ()
    admission_status = window_admission_status(tuple(admissions), total_steps, update_steps, domain)
    return UnifiedExecution(
        version=domain.version,
        domain=domain,
        initial=initial,
        status=status,
        reason=reason,
        requested_steps=total_steps,
        update_steps=update_steps,
        steps=rows,
        plans=tuple(controller.plans) if controller else (),
        terminal_proof_digest=controller.terminal_proof_digest if controller else "",
        tracking_status=cycle_tracking_status(rows, admission_status),
        economic_proposals=tuple(proposals),
        planning_windows=tuple(windows),
        target_admissions=tuple(admissions),
        assess_all_windows=True,
        target_admission_status=admission_status,
        hard_task=assess_hard_task(
            domain, tuple(controller.plans) if controller else (), rows, status
        ),
    )
