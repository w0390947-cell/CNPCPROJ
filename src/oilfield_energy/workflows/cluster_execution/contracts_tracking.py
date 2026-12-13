"""Recorded minute-level device tracking from legacy execution runs."""

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from ...modules.control.contracts import RestorationEvidence, StorageDynamicsRecord


@dataclass
class DeviceTrackingResult:
    name: str
    time_minutes: NDArray[np.float64]
    pcc_command_mw: NDArray[np.float64]
    pcc_actual_mw: NDArray[np.float64]
    qcc_command_mvar: NDArray[np.float64]
    qcc_actual_mvar: NDArray[np.float64]
    p_tracking_rmse_mw: float
    q_tracking_rmse_mvar: float
    no_reverse_violations_before_safety: int
    no_reverse_violations_after_safety: int
    pf_violations_after_safety: int
    safety_interventions: int
    network_feedback: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    network_context: dict[str, object] = field(default_factory=dict[str, object])
    network_security_passed: bool = False
    network_invalid_steps: int = 0
    network_violation_steps: int = 0
    network_recovery_blocked: NDArray[np.bool_] = field(
        default_factory=lambda: np.empty(0, dtype=bool)
    )
    wind_command_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    wind_available_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    wind_actual_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    execution_evidence_version: Literal["minute-execution-v2"] | None = None
    wind_resource_actual_mw: dict[str, NDArray[np.float64]] = field(
        default_factory=dict[str, NDArray[np.float64]]
    )
    wind_availability_limited_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    pv_availability_limited_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    pv_plan_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    pv_available_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    pv_control_target_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    pv_actual_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    pv_station_plan_mw: dict[str, NDArray[np.float64]] = field(
        default_factory=dict[str, NDArray[np.float64]]
    )
    pv_station_available_mw: dict[str, NDArray[np.float64]] = field(
        default_factory=dict[str, NDArray[np.float64]]
    )
    pv_station_control_target_mw: dict[str, NDArray[np.float64]] = field(
        default_factory=dict[str, NDArray[np.float64]]
    )
    pv_station_actual_mw: dict[str, NDArray[np.float64]] = field(
        default_factory=dict[str, NDArray[np.float64]]
    )
    storage_actual_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    reactive_resource_plan_mvar: dict[str, NDArray[np.float64]] = field(
        default_factory=dict[str, NDArray[np.float64]]
    )
    reactive_resource_target_mvar: dict[str, NDArray[np.float64]] = field(
        default_factory=dict[str, NDArray[np.float64]]
    )
    reactive_resource_actual_mvar: dict[str, NDArray[np.float64]] = field(
        default_factory=dict[str, NDArray[np.float64]]
    )
    wind_reactive_actual_mvar: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    pv_reactive_actual_mvar: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    storage_reactive_actual_mvar: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    svg_reactive_actual_mvar: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    reactive_dispatch_unserved_mvar: NDArray[np.float64] = field(
        default_factory=lambda: np.empty(0)
    )
    shancheng_reactive_command_accepted: NDArray[np.bool_] = field(
        default_factory=lambda: np.empty(0, dtype=bool)
    )
    reactive_execution_known: NDArray[np.bool_] = field(
        default_factory=lambda: np.empty(0, dtype=bool)
    )
    hard_wind_storage_target_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    hard_safety_unserved_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    hard_wind_storage_command_accepted: NDArray[np.bool_] = field(
        default_factory=lambda: np.empty(0, dtype=bool)
    )
    measured_pv_curtailment_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    pcc_before_local_safety_mw: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    local_reverse_flow_reduction_mw: NDArray[np.float64] = field(
        default_factory=lambda: np.empty(0)
    )
    local_power_factor_adjustment_mvar: NDArray[np.float64] = field(
        default_factory=lambda: np.empty(0)
    )
    actual_power_factor: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    storage_energy_mwh: NDArray[np.float64] = field(default_factory=lambda: np.empty(0))
    restoration_evidence: tuple[RestorationEvidence, ...] = ()
    storage_dynamics: tuple[StorageDynamicsRecord, ...] = ()
    storage_soc_within_limits: NDArray[np.bool_] = field(
        default_factory=lambda: np.empty(0, dtype=bool)
    )
    local_reverse_flow_interventions: int = 0
    local_power_factor_interventions: int = 0
