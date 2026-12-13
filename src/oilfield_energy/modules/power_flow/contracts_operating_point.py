"""Fixed net demand, AC operating limits and per-point evidence."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import isfinite
from types import MappingProxyType
from typing import Mapping

from .contracts_numerics import FlowNumerics


class ScenarioStatus(str, Enum):
    SECURE = "secure"
    TRANSFER_SECURE = "transfer_secure"
    VIOLATION = "violation"
    ISLANDED = "islanded"
    UNSUPPORTED = "unsupported"
    INVALID_INPUT = "invalid_input"
    NOT_CONVERGED = "not_converged"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True)
class NetworkOperatingPoint:
    """已归一化的负荷减设备出力；不含固定并联补偿。ID可采用真实时间戳。

    quality_valid/coherent由调用层判定。None/NaN/缺列/坏快照将逐点报告，
    不把最后一个值作为当前真实值。source应标明量测/估计/优化计划及版本。
    """

    point_id: str
    source: str
    p_demand_mw_by_bus: Mapping[str, float | None]
    q_demand_mvar_by_bus: Mapping[str, float | None]
    quality_valid: bool
    coherent: bool

    def __post_init__(self) -> None:
        if not self.point_id.strip() or not self.source.strip():
            raise ValueError("point_id and source are required")
        for name in ("p_demand_mw_by_bus", "q_demand_mvar_by_bus"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))


@dataclass(frozen=True)
class NetworkSecurityLimits:
    """调用者显式给出研究范围内限值；核心不猜测现场定值。"""

    voltage_min_pu: float
    voltage_max_pu: float
    pcc_import_min_mw: float
    pcc_import_max_mw: float
    power_factor_min: float
    comparison_tolerance: float = 1e-6
    flow_tolerance: float = 1e-10
    max_iterations: int = 100
    power_tolerance_pu: float = 1e-8
    singular_voltage_pu: float = 1e-8

    def __post_init__(self) -> None:
        FlowNumerics(self.flow_tolerance, self.power_tolerance_pu, self.singular_voltage_pu)
        numbers = (
            self.voltage_min_pu,
            self.voltage_max_pu,
            self.pcc_import_min_mw,
            self.pcc_import_max_mw,
            self.power_factor_min,
            self.comparison_tolerance,
            self.flow_tolerance,
        )
        if not all(isfinite(value) for value in numbers):
            raise ValueError("security limits must be finite")
        if not 0 < self.voltage_min_pu < self.voltage_max_pu:
            raise ValueError("invalid voltage limits")
        if self.pcc_import_min_mw > self.pcc_import_max_mw:
            raise ValueError("invalid PCC import limits")
        if not 0 <= self.power_factor_min <= 1:
            raise ValueError("invalid power factor limit")
        if self.comparison_tolerance < 0 or self.flow_tolerance <= 0:
            raise ValueError("invalid numeric tolerance")
        if type(self.max_iterations) is not int or self.max_iterations < 1:
            raise ValueError("max_iterations must be a positive integer")


@dataclass(frozen=True)
class SecurityViolation:
    code: str
    asset_id: str
    actual: float
    limit: float


@dataclass(frozen=True)
class BusFlowResult:
    bus_id: str
    voltage_pu: float
    fixed_shunt_q_mvar: float
    voltage_kv: float | None = None


@dataclass(frozen=True)
class BranchFlowResult:
    branch_id: str
    parent_bus_id: str
    child_bus_id: str
    tap_ratio: float
    sending_p_mw: float
    sending_q_mvar: float
    receiving_p_mw: float
    receiving_q_mvar: float
    loading_pu: float
    active_loss_mw: float
    reactive_loss_mvar: float
    kind: str | None = None
    sending_current_a: float | None = None
    receiving_current_a: float | None = None


@dataclass(frozen=True)
class PointFlowResult:
    point_id: str
    source: str
    status: ScenarioStatus
    reasons: tuple[str, ...] = ()
    iterations: int | None = None
    pcc_import_mw: float | None = None
    pcc_reactive_mvar: float | None = None
    power_factor: float | None = None
    loss_mw: float | None = None
    reactive_loss_mvar: float | None = None
    buses: tuple[BusFlowResult, ...] = ()
    branches: tuple[BranchFlowResult, ...] = ()
    violations: tuple[SecurityViolation, ...] = ()
    maximum_power_balance_residual_pu: float | None = None
