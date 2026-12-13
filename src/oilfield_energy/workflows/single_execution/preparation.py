"""Pure preparation of one certified device cycle; no state is committed."""

from fractions import Fraction as F

from oilfield_energy.modules.control.api import (
    balance_policy_command,
    energy_return_command,
)
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    execute_tube_command,
    point_box,
    tube_contains,
    tube_hull,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceState,
    TubeCommand,
)

from .certificates import (
    device_model_at,
    unified_network_box,
    validate_unified_observation,
)
from .contracts_preparation import PreparedUnifiedCycle
from .contracts_unified import (
    SingleForecastEnvelope,
    UnifiedDomain,
    UnifiedPlanCertificate,
)
from .load_dynamics import endpoint_forecast, finite_path_forecast, path_forecast
from .network import (
    finite_transition_network_box,
    require_finite_path_boundaries,
    standby_transition_network_box,
)


def prepare_certified_cycle(
    domain: UnifiedDomain,
    state: DeviceState,
    expected: DeviceBox,
    step: int,
    plan: UnifiedPlanCertificate,
    observed: SingleForecastEnvelope,
    *,
    command_override: TubeCommand | None = None,
) -> PreparedUnifiedCycle:
    """Calculate a modeled response using the retained proof, without execution.

    The caller owns admission of the plan, terminal proof and current context.
    This operation rechecks one observed transition; it does not independently
    admit a new plan or establish field execution/communication guarantees.
    """
    k = step
    offset = k - plan.start_step
    if domain.finite_backup is not None and (k >= len(domain.forecasts) or offset >= len(plan.commands)):
        raise ValueError("执行分钟超出有限时段备用证书")
    if offset < 0 or not tube_contains(expected, state):
        raise ValueError("State or step lies outside the retained continuation")
    validate_unified_observation(domain, k, observed)
    tracking = plan.tracking
    feedback_policy = tracking is not None and offset < len(tracking.policies)
    command = (
        plan.commands[offset]
        if offset < len(plan.commands)
        else domain.terminal_command
    )
    if feedback_policy:
        assert tracking is not None
        command = balance_policy_command(
            device_model_at(domain, k),
            state,
            tracking.policies[offset],
            float(sum((F(b.p_mw.low) for b in observed.loads), F(0))),
            float(sum((F(b.q_mvar.low) for b in observed.loads), F(0))),
        )
    recovery = plan.task_continuation
    recovery_offset = k - recovery.recovery_start_step if recovery else -1
    energy_feedback = recovery is not None and 0 <= recovery_offset < len(
        recovery.policies
    )
    if energy_feedback:
        assert recovery is not None
        command = energy_return_command(
            device_model_at(domain, k),
            state,
            recovery.policies[recovery_offset],
        )
    if command_override is not None:
        command = command_override
    # Recompute the retained prefix against the observed state before commit.
    source = point_box(state) if feedback_policy or energy_feedback or command_override is not None else expected
    transition = certify_device_transition(device_model_at(domain, k), source, command)
    loads = (path_forecast(domain, k)
             if domain.research.within_step_disturbance == "bounded_load_change" else observed)
    backup = domain.finite_backup
    if backup is not None and (backup.required_receiving_branches or (
        domain.research.check_finite_load_switch and domain.research.finite_backup_ac_bisections
    )):
        loads = finite_path_forecast(domain, k)
    if (
        domain.research.finite_backup_ac_bisections
        and (domain.finite_backup is not None or domain.command_energy_schedule is not None)
    ):
        network = finite_transition_network_box(domain, transition, loads)
    elif feedback_policy and tracking is not None and tracking.standby_goal is not None:
        network = standby_transition_network_box(domain, transition, loads)
    else:
        network = unified_network_box(domain, transition.path, loads)
    if not network.certified:
        raise ValueError(
            "observed predicted path fails its AC certificate: " + network.reason
        )
    if backup is not None:
        require_finite_path_boundaries(
            domain, k, source, transition.endpoint, network, backup.required_receiving_branches,
        )
    after = execute_tube_command(device_model_at(domain, k), state, command)
    if not tube_contains(transition.endpoint, after):
        raise ValueError("predicted response escaped its certified enclosure")
    if feedback_policy:
        assert tracking is not None
        if not tube_contains(tracking.tubes[offset + 1], after):
            raise ValueError("predicted feedback escaped its target tracking tube")
    if energy_feedback:
        assert recovery is not None
        if not tube_contains(recovery.tubes[recovery_offset + 1], after):
            raise ValueError("predicted energy feedback escaped its task tube")
    endpoint = unified_network_box(
        domain, point_box(after), endpoint_forecast(domain, k, observed)
    )
    p, q = endpoint.pcc_p_mw, endpoint.pcc_q_mvar
    if not endpoint.certified or p is None or q is None:
        raise ValueError("predicted endpoint has no AC enclosure")
    expected_next = (
        tracking.tubes[offset + 1]
        if feedback_policy and tracking is not None
        else recovery.tubes[recovery_offset + 1]
        if energy_feedback and recovery is not None
        else transition.endpoint
    )
    if command_override is not None:
        if tube_hull(expected_next, transition.endpoint) != expected_next:
            raise ValueError("设备指令的响应超出已认证的后续状态范围")
        if tracking is not None and tracking.deadline_step <= step + 1 <= tracking.guaranteed_until_step:
            certified_endpoint = unified_network_box(
                domain, transition.endpoint, endpoint_forecast(domain, k, observed)
            )
            p_box, q_box = certified_endpoint.pcc_p_mw, certified_endpoint.pcc_q_mvar
            if (
                not certified_endpoint.certified or p_box is None or q_box is None
                or max(abs(p_box.low - tracking.target_p_mw), abs(p_box.high - tracking.target_p_mw)) > domain.p_band_mw
                or max(abs(q_box.low - tracking.target_q_mvar), abs(q_box.high - tracking.target_q_mvar)) > domain.q_band_mvar
            ):
                raise ValueError("设备指令无法保持已接纳的 PCC 跟踪承诺")
    return PreparedUnifiedCycle(
        command=command,
        predicted_endpoint=after,
        transition=transition,
        path_network=network,
        endpoint_network=endpoint,
        expected_next=expected_next,
        feedback_policy=feedback_policy,
        energy_feedback=energy_feedback,
    )
