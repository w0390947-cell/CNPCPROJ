"""Admit scheduled overrides against the retained automatic continuation."""

from collections.abc import Iterator

from oilfield_energy.modules.control.api import approach_device_command
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import DeviceState, TubeCommand
from oilfield_energy.modules.studies.api import check_command_energy, command_candidates
from oilfield_energy.modules.studies.contracts import DeviceCommandEvent

from .certificates import certify_unified_plan
from .contracts_preparation import PreparedUnifiedCycle
from .contracts_unified import SingleForecastEnvelope, UnifiedDomain, UnifiedPlanCertificate
from .network import device_model_at
from .preparation import prepare_certified_cycle


def _command_prefix(
    domain: UnifiedDomain,
    plan: UnifiedPlanCertificate,
    step: int,
    first: TubeCommand,
    requests: tuple[DeviceCommandEvent, ...],
    stop: int,
    fraction: float,
    *,
    storage_only: bool,
) -> tuple[TubeCommand, ...]:
    positions = {r.resource_id: i for i, r in enumerate(domain.devices.resources)}
    prefix: list[TubeCommand] = []
    for k in range(step, stop):
        offset = k - plan.start_step
        base = plan.commands[offset] if offset < len(plan.commands) else domain.terminal_command
        base = first if k == step else base
        p, q = list(base.p_mw), list(base.q_mvar)
        for event in requests:
            if k < event.end_minute:
                i = positions[event.device_id]
                scale_p = (
                    fraction
                    if not storage_only or domain.devices.resources[i].kind == "storage"
                    else 1.0
                )
                p[i] = first.p_mw[i] * scale_p
                q[i] = first.q_mvar[i] if storage_only else first.q_mvar[i] * fraction
        prefix.append(TubeCommand(p_mw=tuple(p), q_mvar=tuple(q)))
    return tuple(prefix)


def _prefixes(
    domain: UnifiedDomain,
    plan: UnifiedPlanCertificate,
    step: int,
    candidates: tuple[TubeCommand, ...],
    requests: tuple[DeviceCommandEvent, ...],
    guarded: bool,
) -> Iterator[tuple[tuple[TubeCommand, ...], bool, bool, bool]]:
    if not guarded:
        for index, command in enumerate(candidates):
            yield (command,), index > 0, False, False
        return
    end = min(len(domain.forecasts), max(event.end_minute for event in requests))
    storage_ids = {r.resource_id for r in domain.devices.resources if r.kind == "storage"}
    preserve_other_setpoints = any(
        e.device_id in storage_ids and e.p_mw != 0 for e in requests
    ) and any(e.device_id not in storage_ids or e.q_mvar != 0 for e in requests)
    for stop in dict.fromkeys((end, step + 1)):
        for fraction in (1.0, 0.75, 0.5, 0.25, 0.125, 0.0625):
            for index, command in enumerate(candidates):
                prefix = _command_prefix(
                    domain, plan, step, command, requests, stop, fraction, storage_only=False
                )
                if fraction < 1.0 and preserve_other_setpoints:
                    # Prefer changing only the requested storage active power.
                    # Preserve other equipment and reactive setpoints when jointly feasible.
                    limited = _command_prefix(
                        domain, plan, step, command, requests, stop, fraction, storage_only=True
                    )
                    if limited != prefix:
                        yield limited, index > 0, True, stop < end
                yield prefix, index > 0, fraction < 1.0, stop < end


def admit_command(
    domain: UnifiedDomain,
    state: DeviceState,
    step: int,
    plan: UnifiedPlanCertificate,
    prepared: PreparedUnifiedCycle,
    observed: SingleForecastEnvelope,
    requests: tuple[DeviceCommandEvent, ...],
    bounds: dict[str, tuple[float, float]],
    require_task: bool,
) -> tuple[UnifiedPlanCertificate | None, PreparedUnifiedCycle, str, bool]:
    candidates = command_candidates(
        device_model_at(domain, step),
        state,
        prepared.command,
        requests,
        device_model_at(domain, step + 1),
        rated_model=domain.devices,
        project=approach_device_command,
    )
    schedule = domain.command_energy_schedule
    guarded = schedule is not None and step < len(schedule.commands)
    first_failure = ""
    failure = "没有可校核的设备指令"
    initial = point_box(state)
    for prefix, projected, reduced, shortened in _prefixes(
        domain, plan, step, candidates, requests, guarded
    ):
        if not prefix:
            continue
        command, *_ = prefix
        try:
            if len(prefix) > 1:
                certify_unified_plan(domain, initial, step, prefix, require_task=require_task)
            # Retain an automatic suffix even when the full manual duration is feasible.
            if prepared.feedback_policy or prepared.energy_feedback:
                replacement = None
                cycle = prepare_certified_cycle(
                    domain, state, initial, step, plan, observed, command_override=command
                )
            else:
                replacement = certify_unified_plan(
                    domain, initial, step, (command,), require_task=require_task
                )
                cycle = prepare_certified_cycle(domain, state, initial, step, replacement, observed)
                if cycle.command != command:
                    raise ValueError("已认证的储能恢复策略优先于设备指令")
            check_command_energy(cycle.transition.endpoint, bounds)
        except ValueError as exc:
            failure = str(exc)
            first_failure = first_failure or failure
            continue
        reason = "按可用能力及响应约束调整后通过执行校核" if projected else "通过执行校核"
        if reduced or shortened:
            actions: list[str] = []
            if reduced:
                actions.append("降低功率")
            if shortened:
                actions.append("本分钟结束后交回自动控制")
            reason = (
                f"原指令未通过续接校核（{first_failure}），调整方案已获证：{'，'.join(actions)}"
            )
        return replacement, cycle, reason, shortened
    raise ValueError(f"{first_failure}，本分钟沿已校核的自动计划执行" if guarded else failure)
