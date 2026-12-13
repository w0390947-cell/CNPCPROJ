"""Assemble the SCIP reference and independent AC recovery."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from time import monotonic
from typing import Literal

import numpy as np

from ...kernel.observability import ExecutionObserver
from ...modules.dispatch.contracts import (
    ACRecoveryPolicy,
    ComputationQualityPolicy,
    JointNetworkTarget,
    OptimizationResult,
    PCCTrackingLimits,
)
from ...modules.dispatch.contracts_numerical import ProjectCase
from ...modules.dispatch.scip import solve_case_misocp as _solve_scip
from ...modules.grid.api import validate_legacy_network_alignment
from ...workflows.simulation.ac_recovery import (
    ACConsistencyConfig,
    ACConsistencyResult,
    solve_prepared_ac_consistency,
)
from ...workflows.simulation.api import validate_ac_dispatch


def solve_case_misocp(
    case: ProjectCase,
    microgrid_names: Sequence[str] | None = None,
    *,
    storage_enabled: bool = True,
    cluster_coordination: bool = True,
    pcc_targets: Mapping[str, Mapping[str, np.ndarray]] | None = None,
    tracking_limits: PCCTrackingLimits | None = None,
    p_tracking_penalty_cny_per_mw: float = 20_000.0,
    q_tracking_penalty_cny_per_mvar: float = 8_000.0,
    time_limit_seconds: float = 300.0,
    relative_gap: float = 1e-4,
    relax_storage_binaries: bool = False,
    extra_loss_tightening_cny_per_mwh: float = 0.0,
    voltage_security_margin_pu: float = 0.0,
    display_solver_output: bool = False,
    p_grid_security_floors_mw: Mapping[str, np.ndarray] | None = None,
    joint_network_target: JointNetworkTarget | None = None,
    exact_ac_physics: bool = False,
    objective_mode: Literal["original", "feasibility"] = "original",
    feasibility_start: bool = False,
    trace: ExecutionObserver | None = None,
) -> OptimizationResult:
    """建立并求解集中式或单区域MISOCP Branch Flow模型。"""
    return _solve_scip(
        case,
        microgrid_names,
        storage_enabled=storage_enabled,
        cluster_coordination=cluster_coordination,
        pcc_targets=pcc_targets,
        tracking_limits=tracking_limits,
        p_tracking_penalty_cny_per_mw=p_tracking_penalty_cny_per_mw,
        q_tracking_penalty_cny_per_mvar=q_tracking_penalty_cny_per_mvar,
        time_limit_seconds=time_limit_seconds,
        relative_gap=relative_gap,
        relax_storage_binaries=relax_storage_binaries,
        extra_loss_tightening_cny_per_mwh=extra_loss_tightening_cny_per_mwh,
        voltage_security_margin_pu=voltage_security_margin_pu,
        display_solver_output=display_solver_output,
        p_grid_security_floors_mw=p_grid_security_floors_mw,
        joint_network_target=joint_network_target,
        exact_ac_physics=exact_ac_physics,
        objective_mode=objective_mode,
        feasibility_start=feasibility_start,
        trace=trace,
        resolve_network=validate_legacy_network_alignment,
    )


def solve_case_ac_consistent(
    case: ProjectCase,
    microgrid_names: Sequence[str] | None = None,
    *,
    storage_enabled: bool = True,
    cluster_coordination: bool = True,
    pcc_targets: Mapping[str, Mapping[str, np.ndarray]] | None = None,
    tracking_limits: PCCTrackingLimits | None = None,
    p_tracking_penalty_cny_per_mw: float = 20_000.0,
    q_tracking_penalty_cny_per_mvar: float = 8_000.0,
    time_limit_seconds: float = 300.0,
    relative_gap: float = 1e-4,
    relax_and_certify_storage_binaries: bool = True,
    consistency_config: ACConsistencyConfig | None = None,
    quality_policy: ComputationQualityPolicy | None = None,
    p_grid_security_floors_mw: Mapping[str, np.ndarray] | None = None,
    joint_network_target: JointNetworkTarget | None = None,
    recovery_policy: ACRecoveryPolicy | None = ACRecoveryPolicy(),
    trace: ExecutionObserver | None = None,
    trace_source: str = "reference",
    feasibility_start: bool = False,
) -> ACConsistencyResult:
    """Run the existing MISOCP backend and independently validate its candidate."""
    return solve_prepared_ac_consistency(
        case,
        microgrid_names,
        solve_misocp=solve_case_misocp,
        assess_dispatch=validate_ac_dispatch,
        clock=monotonic,
        storage_enabled=storage_enabled,
        cluster_coordination=cluster_coordination,
        pcc_targets=pcc_targets,
        tracking_limits=tracking_limits,
        p_tracking_penalty_cny_per_mw=p_tracking_penalty_cny_per_mw,
        q_tracking_penalty_cny_per_mvar=q_tracking_penalty_cny_per_mvar,
        time_limit_seconds=time_limit_seconds,
        relative_gap=relative_gap,
        relax_and_certify_storage_binaries=relax_and_certify_storage_binaries,
        consistency_config=consistency_config,
        quality_policy=quality_policy,
        p_grid_security_floors_mw=p_grid_security_floors_mw,
        joint_network_target=joint_network_target,
        recovery_policy=recovery_policy,
        trace=trace,
        trace_source=trace_source,
        feasibility_start=feasibility_start,
    )
