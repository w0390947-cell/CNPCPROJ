"""Run every stage automatically using injected numerical operations."""

from collections.abc import Callable, Sequence

from oilfield_energy.modules.power_flow.api import (
    assess_cluster_import,
    assess_cluster_power_factor,
)
from oilfield_energy.modules.power_flow.contracts import (
    RegionalImport,
    RegionalPCCPower,
)

from .contracts import (
    ClusterExecution,
    ExecutionPolicy,
    ExecutionStage,
    ExecutionStageName,
    ExecutionStatus,
    RegionalExecution,
)
from .full_reserve import certify_full_reserve_box as certify_full_reserve_box
from .interval_forecast import (
    ForecastReplan as ForecastReplan, ForecastReview as ForecastReview, ReserveKey as ReserveKey,
    forecast_ac_check as forecast_ac_check,
    load_deviation as load_deviation, scheduled_box as scheduled_box,
)
from .fleet_feedback import (
    FleetClusterFeedback as FleetClusterFeedback,
    FleetClusterWindow as FleetClusterWindow,
    run_device_feedback as run_device_feedback,
)
from .network_objectives import (
    combine_objectives as combine_objectives,
    observe_objectives as observe_objectives,
    summarize_objectives as summarize_objectives,
)
from .recovery import (
    RecoveryResult as RecoveryResult,
)
from .recovery import (
    RecoveryTrial as RecoveryTrial,
)
from .recovery import (
    run_reference_recovery as run_reference_recovery,
)
from .reserve import observe_storage_reserve as observe_storage_reserve
from .reserve_delivery import certify_cluster_reserve as certify_cluster_reserve
from .reserve_delivery import certify_reserve_service as certify_reserve_service
from .reserve_delivery import observe_reserve_delivery as observe_reserve_delivery
from .reserve_delivery import reserve_activation_command as reserve_activation_command
from .rolling import run_feedback_loop as run_feedback_loop
from .safety_certificates import TerminalCertificateCache as TerminalCertificateCache
from .safety_certificates import certify_continuation as construct_cluster_continuation
from .safety_certificates import certify_physical_step as certify_cluster_physical_step
from .safety_certificates import certify_terminal as certify_cluster_terminal
from .safety_certificates import (
    construct_continuation_steps as construct_continuation_steps,
)
from .safety_certificates import (
    construct_initial_continuation as construct_cluster_initial_continuation,
)
from .safety_certificates import settled as cluster_terminal_contains
from .safety_commands import commands_for_endpoints as project_cluster_endpoints
from .safety_commands import terminal_energy_commands as project_cluster_energy_checkpoint
from .safety_controller import ClusterSafetyController as ClusterSafetyController
from .safety_network import NetworkCertificateCache as NetworkCertificateCache
from .safety_network import bind_cluster_domain as bind_cluster_domain
from .safety_network import certify_joint_pcc as certify_joint_pcc
from .safety_network import certify_joint_boxes as certify_cluster_joint_boxes
from .safety_network import certify_joint_boxes as certify_cluster_network_boxes
from .safety_network import enclose_cluster_cost_power as enclose_cluster_cost_power
from .safety_network import model_at as cluster_model_at
from .safety_network import nodal_demands as cluster_nodal_demands
from .safety_replay import replay_cluster_safety as replay_cluster_safety
from .finite_backup import certify_finite_step as certify_cluster_finite_step
from .finite_backup import finite_continuation as cluster_finite_continuation
from .safety_reserve import certify_state_reserve as certify_cluster_state_reserve
from .safety_verification import continuation_box_at as cluster_continuation_box_at
from .safety_verification import (
    verify_cluster_continuation as verify_cluster_continuation,
)

__all__ = [
    "ForecastReplan", "ForecastReview", "ReserveKey",
    "forecast_ac_check", "load_deviation", "scheduled_box",
    "NetworkCertificateCache",
    "TerminalCertificateCache",
    "enclose_cluster_cost_power",
    "ClusterSafetyController",
    "replay_cluster_safety",
    "certify_cluster_finite_step",
    "cluster_finite_continuation",
    "verify_cluster_continuation",
    "bind_cluster_domain",
    "cluster_model_at",
    "cluster_nodal_demands",
    "certify_cluster_network_boxes",
    "certify_cluster_physical_step",
    "construct_cluster_continuation",
    "certify_cluster_terminal",
    "cluster_terminal_contains",
    "cluster_continuation_box_at",
    "certify_full_reserve_box",
    "project_cluster_endpoints",
    "project_cluster_energy_checkpoint",
    "construct_cluster_initial_continuation",
    "construct_continuation_steps",
    "certify_cluster_joint_boxes",
    "certify_cluster_state_reserve",
    "RecoveryResult",
    "RecoveryTrial",
    "run_reference_recovery",
    "observe_storage_reserve",
    "certify_reserve_service",
    "certify_cluster_reserve",
    "reserve_activation_command",
    "observe_reserve_delivery",
    "run_feedback_loop",
    "run_device_feedback",
    "FleetClusterFeedback",
    "FleetClusterWindow",
    "combined_status",
    "executable_regional_plan",
    "verify_execution",
]


def combined_status(values: Sequence[ExecutionStatus]) -> ExecutionStatus:
    if "violated" in values:
        return "violated"
    if values and all(v == "passed" for v in values):
        return "passed"
    if values and all(v == "not_computed" for v in values):
        return "not_computed"
    return "unknown"


def executable_regional_plan(region: RegionalExecution) -> bool:
    """Required plan certificates must all exist and pass before adoption."""
    return region.executable_plan


def verify_execution(
    *,
    names: tuple[str, ...],
    limit_mw: float,
    converged: bool,
    storage_enabled: bool,
    policy: ExecutionPolicy,
    dataset_sha256: str | None,
    run_stage: Callable[[ExecutionStageName], tuple[RegionalExecution, ...]],
    progress: Callable[[str], None],
) -> ClusterExecution:
    stages: list[ExecutionStage] = []
    labels: dict[ExecutionStageName, str] = {
        "day_ahead": "自动落实 ADMM 区域设备计划并执行独立 AC 校核",
        "intraday": "自动滚动更新日内计划并执行分钟级状态反馈",
        "minute": "汇总分钟级设备响应并复核集群约束",
    }
    for stage, label in labels.items():
        progress(label)
        regions = run_stage(stage) if converged or policy.cluster_safety is not None else ()
        if regions and ({r.region for r in regions} != set(names) or len(regions) != len(names)):
            raise ValueError("execution evidence must cover each region exactly once")
        trajectories = tuple(
            RegionalImport(
                r.region,
                r.time_minutes,
                r.p_mw,
                (_physical_evidence_valid(r),) * len(r.p_mw),
            )
            for r in regions
            if r.p_mw
        )
        assessment = assess_cluster_import(
            stage=stage,
            expected_regions=names,
            trajectories=trajectories,
            limit_mw=limit_mw,
            computed=bool(trajectories),
        )
        statuses: list[ExecutionStatus] = [r.status for r in regions]
        statuses.append(assessment.status)
        pf_assessment = None
        if policy.cluster_power_factor is not None and (
            stage != "minute" or policy.cluster_safety is not None
        ):
            pf_assessment = assess_cluster_power_factor(
                stage=stage,
                expected_regions=names,
                trajectories=tuple(
                    RegionalPCCPower(
                        r.region,
                        r.time_minutes,
                        r.p_mw,
                        r.q_mvar,
                        (_physical_evidence_valid(r),) * len(r.p_mw),
                    )
                    for r in regions
                    if r.p_mw
                ),
                policy=policy.cluster_power_factor,
                computed=bool(trajectories),
            )
            statuses.append(pf_assessment.status)
        status = combined_status(statuses)
        stages.append(
            ExecutionStage(
                stage=stage,
                status=status,
                reason="ADMM 未收敛，未将其参考作为执行目标" if not converged else "",
                regions=regions,
                cluster_import=assessment,
                cluster_power_factor=pf_assessment,
            )
        )
    return ClusterExecution(
        status=combined_status([s.status for s in stages]),
        storage_enabled=storage_enabled,
        policy=policy,
        dataset_sha256=dataset_sha256,
        stages=tuple(stages),
    )


def _physical_evidence_valid(region: RegionalExecution) -> bool:
    continuous = [c for c in region.checks if c.code == "CLUSTER_INTERVAL_SAFETY"]
    if continuous:
        return all(c.status == "passed" for c in continuous)
    if region.adoption_basis == "ac_feasible_recovery" and region.adoption_checks_passed:
        return True
    return all(c.status != "unknown" for c in region.checks)
