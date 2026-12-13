"""Network inventory, operating states and resolved topology contracts."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from math import isclose, isfinite
from types import MappingProxyType


class NetworkModelError(ValueError):
    """网络台账、运行方式或求解器适配不满足要求。"""


class NetworkPhaseModel(str, Enum):
    BALANCED_POSITIVE_SEQUENCE = "balanced_positive_sequence"
    THREE_PHASE_UNBALANCED = "three_phase_unbalanced"


class NetworkBranchKind(str, Enum):
    LINE = "line"
    TRANSFORMER = "transformer"


class ShuntKind(str, Enum):
    CAPACITOR = "capacitor"
    REACTOR = "reactor"


@dataclass(frozen=True)
class NetworkDataProvenance:
    """网络数据包的来源和批准状态。

    ``synthetic`` 与 ``approved_for_field_use`` 互斥，避免合成台账被误标为现场
    台账。正式现场模型必须同时给出审批人和审批时间。
    """

    source: str
    dataset_version: str
    synthetic: bool = False
    approved_for_field_use: bool = False
    approved_by: str | None = None
    approved_at_utc: datetime | None = None

    def __post_init__(self) -> None:
        if not self.source.strip():
            raise NetworkModelError("network provenance source must not be empty")
        if not self.dataset_version.strip():
            raise NetworkModelError("network dataset version must not be empty")
        if self.synthetic and self.approved_for_field_use:
            raise NetworkModelError("synthetic network data cannot be approved for field use")
        if self.approved_for_field_use and (not self.approved_by or self.approved_at_utc is None):
            raise NetworkModelError(
                "field-approved network data requires approved_by and approved_at_utc"
            )


@dataclass(frozen=True)
class NetworkBus:
    bus_id: str
    name: str
    nominal_voltage_kv: float | None
    provenance: str = ""

    def __post_init__(self) -> None:
        if not self.bus_id.strip():
            raise NetworkModelError("bus_id must not be empty")
        if not self.name.strip():
            raise NetworkModelError(f"bus {self.bus_id} name must not be empty")
        if self.nominal_voltage_kv is not None and (
            not isfinite(self.nominal_voltage_kv) or self.nominal_voltage_kv <= 0.0
        ):
            raise NetworkModelError(f"bus {self.bus_id} nominal voltage must be positive")


@dataclass(frozen=True)
class TransformerTapChanger:
    minimum_position: int
    maximum_position: int
    neutral_position: int
    default_position: int
    step_percent: float

    def __post_init__(self) -> None:
        if not (self.minimum_position <= self.neutral_position <= self.maximum_position):
            raise NetworkModelError("transformer neutral tap is outside tap range")
        if not (self.minimum_position <= self.default_position <= self.maximum_position):
            raise NetworkModelError("transformer default tap is outside tap range")
        if not isfinite(self.step_percent) or self.step_percent < 0.0:
            raise NetworkModelError("transformer tap step must be nonnegative")
        if self.minimum_position != self.maximum_position and self.step_percent == 0.0:
            raise NetworkModelError("a movable tap changer requires a positive tap step")
        # 校验整个分接范围内不会形成零或负变比。
        for position in (self.minimum_position, self.maximum_position):
            if self.ratio_multiplier(position) <= 0.0:
                raise NetworkModelError("transformer tap range produces nonpositive ratio")

    def ratio_multiplier(self, position: int) -> float:
        if not self.minimum_position <= position <= self.maximum_position:
            raise NetworkModelError(f"transformer tap position {position} is out of range")
        return 1.0 + (position - self.neutral_position) * self.step_percent / 100.0


@dataclass(frozen=True)
class SeriesBranch:
    """线路或变压器串联支路。

    变压器 ``fixed_tap_ratio`` 是在两侧各自额定电压基准上的非额定标幺变比，
    不是高压侧/低压侧额定 kV 的直接比值。
    串联 R/X 位于声明方向的 to_bus 侧；反向解析时随变比折算，不保留原数值。
    """

    branch_id: str
    from_bus_id: str
    to_bus_id: str
    kind: NetworkBranchKind
    r_pu: float
    x_pu: float
    s_max_mva: float
    normally_in_service: bool = True
    fixed_tap_ratio: float = 1.0
    phase_shift_degrees: float = 0.0
    tap_changer: TransformerTapChanger | None = None
    provenance: str = ""

    def __post_init__(self) -> None:
        if not self.branch_id.strip():
            raise NetworkModelError("branch_id must not be empty")
        if not self.from_bus_id.strip() or not self.to_bus_id.strip():
            raise NetworkModelError(f"branch {self.branch_id} endpoints must not be empty")
        if self.from_bus_id == self.to_bus_id:
            raise NetworkModelError(f"branch {self.branch_id} cannot be a self-loop")
        if not isfinite(self.r_pu) or not isfinite(self.x_pu):
            raise NetworkModelError(f"branch {self.branch_id} impedance must be finite")
        if self.r_pu < 0.0 or self.x_pu < 0.0 or self.r_pu + self.x_pu <= 0.0:
            raise NetworkModelError(f"branch {self.branch_id} requires nonnegative, nonzero R/X")
        if not isfinite(self.s_max_mva) or self.s_max_mva <= 0.0:
            raise NetworkModelError(f"branch {self.branch_id} capacity must be positive")
        if not isfinite(self.fixed_tap_ratio) or self.fixed_tap_ratio <= 0.0:
            raise NetworkModelError(f"branch {self.branch_id} tap ratio must be positive")
        if not isfinite(self.phase_shift_degrees):
            raise NetworkModelError(f"branch {self.branch_id} phase shift must be finite")
        if self.kind is NetworkBranchKind.LINE and (
            self.tap_changer is not None
            or not isclose(self.fixed_tap_ratio, 1.0, abs_tol=1e-12)
            or not isclose(self.phase_shift_degrees, 0.0, abs_tol=1e-12)
        ):
            raise NetworkModelError(
                f"line {self.branch_id} cannot carry transformer tap/phase-shift data"
            )

    def tap_ratio(self, position: int | None = None) -> float:
        if self.tap_changer is None:
            if position is not None:
                raise NetworkModelError(f"branch {self.branch_id} has no tap changer")
            return self.fixed_tap_ratio
        selected = self.tap_changer.default_position if position is None else position
        return self.fixed_tap_ratio * self.tap_changer.ratio_multiplier(selected)


@dataclass(frozen=True)
class NetworkSwitch:
    switch_id: str
    controlled_branch_id: str
    normally_closed: bool = True
    provenance: str = ""

    def __post_init__(self) -> None:
        if not self.switch_id.strip() or not self.controlled_branch_id.strip():
            raise NetworkModelError("switch id and controlled branch id must not be empty")


@dataclass(frozen=True)
class ShuntCompensator:
    """并联电容/电抗器台账。

    ``q_per_step_mvar`` 是母线电压为 1 pu 时每档的额定无功；实际注入按
    ``Q = Q_nominal * |V|²`` 计算。
    """

    shunt_id: str
    bus_id: str
    kind: ShuntKind
    q_per_step_mvar: float
    minimum_steps: int
    maximum_steps: int
    default_steps: int
    normally_in_service: bool = True
    provenance: str = ""

    def __post_init__(self) -> None:
        if not self.shunt_id.strip() or not self.bus_id.strip():
            raise NetworkModelError("shunt id and bus id must not be empty")
        if not isfinite(self.q_per_step_mvar) or self.q_per_step_mvar <= 0.0:
            raise NetworkModelError(f"shunt {self.shunt_id} step size must be positive")
        if not self.minimum_steps <= self.default_steps <= self.maximum_steps:
            raise NetworkModelError(f"shunt {self.shunt_id} default step is out of range")
        if self.minimum_steps < 0:
            raise NetworkModelError(f"shunt {self.shunt_id} minimum step cannot be negative")

    def reactive_power_mvar(self, steps: int) -> float:
        if not self.minimum_steps <= steps <= self.maximum_steps:
            raise NetworkModelError(f"shunt {self.shunt_id} step {steps} is out of range")
        sign = 1.0 if self.kind is ShuntKind.CAPACITOR else -1.0
        return sign * self.q_per_step_mvar * steps


@dataclass(frozen=True)
class SwitchState:
    switch_id: str
    closed: bool


@dataclass(frozen=True)
class BranchServiceState:
    branch_id: str
    in_service: bool


@dataclass(frozen=True)
class TransformerTapPosition:
    branch_id: str
    position: int


@dataclass(frozen=True)
class ShuntOperatingPoint:
    shunt_id: str
    in_service: bool
    steps: int


@dataclass(frozen=True)
class NetworkOperatingMode:
    mode_id: str
    description: str
    switch_states: tuple[SwitchState, ...] = ()
    branch_states: tuple[BranchServiceState, ...] = ()
    transformer_taps: tuple[TransformerTapPosition, ...] = ()
    shunt_operating_points: tuple[ShuntOperatingPoint, ...] = ()
    provenance: str = ""

    def __post_init__(self) -> None:
        if not self.mode_id.strip():
            raise NetworkModelError("operating mode id must not be empty")
        _require_unique((item.switch_id for item in self.switch_states), "mode switch")
        _require_unique((item.branch_id for item in self.branch_states), "mode branch")
        _require_unique((item.branch_id for item in self.transformer_taps), "mode tap")
        _require_unique((item.shunt_id for item in self.shunt_operating_points), "mode shunt")


@dataclass(frozen=True)
class NetworkContingency:
    contingency_id: str
    outaged_branch_ids: tuple[str, ...]
    description: str = ""
    enabled: bool = True
    provenance: str = ""

    def __post_init__(self) -> None:
        if not self.contingency_id.strip():
            raise NetworkModelError("contingency id must not be empty")
        if not self.outaged_branch_ids:
            raise NetworkModelError("contingency must remove at least one branch")
        _require_unique(self.outaged_branch_ids, "contingency branch")

    @property
    def order(self) -> int:
        return len(self.outaged_branch_ids)


@dataclass(frozen=True)
class NetworkModelV2:
    network_id: str
    base_mva: float
    pcc_bus_id: str
    buses: tuple[NetworkBus, ...]
    branches: tuple[SeriesBranch, ...]
    operating_modes: tuple[NetworkOperatingMode, ...]
    default_operating_mode_id: str
    provenance: NetworkDataProvenance
    phase_model: NetworkPhaseModel = NetworkPhaseModel.BALANCED_POSITIVE_SEQUENCE
    switches: tuple[NetworkSwitch, ...] = ()
    shunts: tuple[ShuntCompensator, ...] = ()
    contingencies: tuple[NetworkContingency, ...] = ()

    def __post_init__(self) -> None:
        if not self.network_id.strip():
            raise NetworkModelError("network_id must not be empty")
        if not isfinite(self.base_mva) or self.base_mva <= 0.0:
            raise NetworkModelError("network base_mva must be positive")
        if not self.buses:
            raise NetworkModelError("network requires at least one bus")
        if not self.operating_modes:
            raise NetworkModelError("network requires at least one operating mode")


@dataclass(frozen=True)
class ResolvedBranch:
    branch_id: str
    parent: str
    child: str
    kind: NetworkBranchKind
    r_pu: float
    x_pu: float
    s_max_mva: float
    tap_ratio: float
    phase_shift_degrees: float

    @property
    def name(self) -> str:
        """兼容现有 ``Line.name`` 的只读别名。"""
        return self.branch_id


@dataclass(frozen=True)
class ResolvedNetwork:
    network_id: str
    base_mva: float
    pcc_bus_id: str
    operating_mode_id: str
    contingency_id: str | None
    phase_model: NetworkPhaseModel
    buses: tuple[NetworkBus, ...]
    branches: tuple[ResolvedBranch, ...]
    shunt_q_nominal_mvar_by_bus: Mapping[str, float]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "shunt_q_nominal_mvar_by_bus",
            MappingProxyType(dict(self.shunt_q_nominal_mvar_by_bus)),
        )

    @property
    def shunt_q_mvar_by_bus(self) -> Mapping[str, float]:
        """兼容别名；值是 1 pu 下的额定无功，不是任意电压下的实际无功。"""
        return self.shunt_q_nominal_mvar_by_bus


@dataclass(frozen=True)
class NetworkReadiness:
    structurally_valid: bool
    radial_connected: bool
    current_solver_compatible: bool
    field_approved: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    resolved_network: ResolvedNetwork | None = None
    active_branch_ids: tuple[str, ...] = ()
    reachable_bus_ids: tuple[str, ...] = ()
    disconnected_bus_ids: tuple[str, ...] = ()

    @property
    def ready_for_current_solver(self) -> bool:
        return self.structurally_valid and self.radial_connected and self.current_solver_compatible

    @property
    def ready_for_field_case(self) -> bool:
        return self.ready_for_current_solver and self.field_approved

    def require_current_solver_ready(self) -> ResolvedNetwork:
        if not self.ready_for_current_solver or self.resolved_network is None:
            raise NetworkModelError("network is not solver-ready: " + "; ".join(self.blockers))
        return self.resolved_network

    def require_field_ready(self) -> ResolvedNetwork:
        if not self.ready_for_field_case or self.resolved_network is None:
            raise NetworkModelError("network is not field-ready: " + "; ".join(self.blockers))
        return self.resolved_network


def _require_unique(values: Iterable[str], label: str) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for value in values:
        if value in seen:
            duplicates.add(value)
        seen.add(value)
    if duplicates:
        raise NetworkModelError(f"duplicate {label} ids: {sorted(duplicates)}")
