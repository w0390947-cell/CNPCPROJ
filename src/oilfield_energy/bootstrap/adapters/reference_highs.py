"""Assemble the HiGHS reference with the grid resolver."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from ...kernel.observability import ExecutionObserver
from ...modules.dispatch.contracts import OptimizationResult, PCCTrackingLimits
from ...modules.dispatch.contracts_numerical import ProjectCase
from ...modules.dispatch.highs import solve_case as _solve_highs
from ...modules.grid.api import validate_legacy_network_alignment


def solve_case(
    case: ProjectCase,
    microgrid_names: Sequence[str] | None = None,
    *,
    storage_enabled: bool = True,
    cluster_coordination: bool = True,
    pcc_targets: Mapping[str, Mapping[str, np.ndarray]] | None = None,
    tracking_limits: PCCTrackingLimits | None = None,
    p_tracking_penalty_cny_per_mw: float = 20_000.0,
    q_tracking_penalty_cny_per_mvar: float = 8_000.0,
    time_limit_seconds: float = 180.0,
    trace: ExecutionObserver | None = None,
) -> OptimizationResult:
    """建立并求解单微网或多微网协同模型。"""
    return _solve_highs(
        case,
        microgrid_names,
        storage_enabled=storage_enabled,
        cluster_coordination=cluster_coordination,
        pcc_targets=pcc_targets,
        tracking_limits=tracking_limits,
        p_tracking_penalty_cny_per_mw=p_tracking_penalty_cny_per_mw,
        q_tracking_penalty_cny_per_mvar=q_tracking_penalty_cny_per_mvar,
        time_limit_seconds=time_limit_seconds,
        trace=trace,
        resolve_network=validate_legacy_network_alignment,
    )
