"""参数化模拟算例。

所有数据均为研究用途的模拟值，不代表长庆油田真实设备或运行数据。
后续取得真实数据后，仅需替换本模块产生的 :class:`ProjectCase`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Dict, List

import numpy as np

from .modules.dispatch.contracts import (
    PQPlanningInput,
    ReactivePlanningRow,
    StorageReachabilityInput,
    StorageReservePlan,
    StorageWindowTarget,
)
from .modules.resources.contracts import (
    ResourceIdentity,
    ResourceKind,
    SvgCapability,
    WindReactiveCapability,
    WindReactivePolicy,
)

if TYPE_CHECKING:
    from .network_model import NetworkModelV2


@dataclass(frozen=True)
class Line:
    name: str
    parent: str
    child: str
    r_pu: float
    x_pu: float
    s_max_mva: float


@dataclass(frozen=True)
class Storage:
    bus: str
    p_max_mw: float
    e_max_mwh: float
    e_min_mwh: float
    e_initial_mwh: float
    eta_charge: float
    eta_discharge: float
    s_max_mva: float
    # Explicit rolling-window endpoint; None retains the daily-cycle convention.
    e_terminal_mwh: float | None = None

    def __post_init__(self) -> None:
        if self.e_terminal_mwh is not None and (
            not np.isfinite(self.e_terminal_mwh)
            or not self.e_min_mwh <= self.e_terminal_mwh <= self.e_max_mwh
        ):
            raise ValueError("terminal storage energy must lie within physical bounds")

    @property
    def terminal_energy_mwh(self) -> float:
        return self.e_initial_mwh if self.e_terminal_mwh is None else self.e_terminal_mwh


@dataclass(frozen=True)
class MicrogridData:
    name: str
    buses: List[str]
    lines: List[Line]
    pcc_bus: str
    base_mva: float
    maximum_load_mw: float
    p_grid_max_mw: float
    p_grid_min_mw: float
    voltage_min_pu: float
    voltage_max_pu: float
    load_p_mw: Dict[str, np.ndarray]
    load_q_mvar: Dict[str, np.ndarray]
    wind_available_mw: Dict[str, np.ndarray]
    wind_capacity_mw: Dict[str, float]
    wind_capacity_mva: Dict[str, float]
    pv_available_mw: Dict[str, np.ndarray]
    pv_capacity_mw: Dict[str, float]
    pv_capacity_mva: Dict[str, float]
    storage: Storage
    svg_bus: str
    svg_q_min_mvar: float
    svg_q_max_mvar: float
    # 现场能力口径。None 表示合成/旧算例只使用变流器视在容量包络；
    # 真实算例必须显式给出。逐母线开关避免把“有逆变器”误当成“获准调Q”。
    wind_q_abs_over_p_max: Dict[str, float] | None = None
    pv_reactive_enabled: Dict[str, bool] | None = None
    storage_reactive_enabled: bool = True
    # NetworkModelV2 是网络台账的权威契约；``lines`` 暂时保留为当前求解器的
    # 兼容视图。求解前必须校验两者完全一致，不能绕过 V2 使用旧线路列表。
    network_model_v2: NetworkModelV2 | None = None
    network_operating_mode_id: str | None = None
    resource_identities: tuple[ResourceIdentity, ...] = ()
    svg_s_max_mva: float | None = None
    wind_q_abs_max_mvar: Dict[str, float] | None = None
    wind_reactive_policy: str | None = None
    wind_capacity_provenance: Dict[str, str] | None = None
    # Completed startup measurements, keyed by stable resource identity. Empty
    # maps preserve historical idle startup; a declaration must cover both axes.
    initial_resource_p_mw: Dict[str, float] = field(default_factory=dict)
    initial_resource_q_mvar: Dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.wind_q_abs_max_mvar is not None and set(self.wind_q_abs_max_mvar) != set(
            self.wind_capacity_mw
        ):
            raise ValueError("absolute wind Q limits must cover every wind bus")
        if self.wind_reactive_policy is not None:
            policy = WindReactivePolicy(self.wind_reactive_policy)
            if self.wind_q_abs_over_p_max is None or set(self.wind_q_abs_over_p_max) != set(
                self.wind_capacity_mw
            ):
                raise ValueError("explicit wind policy requires per-bus ratios")
            if any(
                not np.isfinite(v) or not 0 <= v <= policy.ratio
                for v in self.wind_q_abs_over_p_max.values()
            ):
                raise ValueError("wind ratio exceeds the selected policy")
            if (
                self.wind_q_abs_max_mvar is None
                or self.wind_capacity_provenance is None
                or set(self.wind_capacity_provenance) != set(self.wind_capacity_mw)
                or not all(self.wind_capacity_provenance.values())
            ):
                raise ValueError("explicit wind policy requires absolute ratings and provenance")
        for bus in self.wind_capacity_mw:
            self.wind_reactive_capability(bus)
        if self.resource_identities:
            expected = (
                {("wind", bus) for bus in self.wind_available_mw}
                | {("pv", bus) for bus in self.pv_available_mw}
                | {("storage", self.storage.bus), ("svg", self.svg_bus)}
            )
            keys = {(r.kind, r.bus_id) for r in self.resource_identities}
            ids = {r.resource_id for r in self.resource_identities}
            if (
                keys != expected
                or len(keys) != len(self.resource_identities)
                or len(ids) != len(keys)
            ):
                raise ValueError(
                    "resource identities must cover each modeled resource exactly once"
                )
        self.svg_capability()
        if self.initial_resource_p_mw or self.initial_resource_q_mvar:
            resources = (
                {self.resource_id("wind", b) for b in self.wind_capacity_mw}
                | {self.resource_id("pv", b) for b in self.pv_capacity_mw}
                | {
                    self.resource_id("storage", self.storage.bus),
                    self.resource_id("svg", self.svg_bus),
                }
            )
            if any(
                set(values) != resources
                or not all(np.isfinite(v) for v in values.values())
                for values in (self.initial_resource_p_mw, self.initial_resource_q_mvar)
            ):
                raise ValueError(
                    "initial P/Q must cover every resource with finite values"
                )

    def resource_id(self, kind: ResourceKind, bus: str) -> str:
        if self.resource_identities:
            for resource in self.resource_identities:
                if (resource.kind, resource.bus_id) == (kind, bus):
                    return resource.resource_id
            raise ValueError(f"missing resource identity: {kind}:{bus}")
        return f"{self.name}:{kind}:{bus}"

    def svg_capability(self) -> SvgCapability:
        # Legacy synthetic cases declared only Q; retain their original envelope.
        apparent = self.svg_s_max_mva
        if apparent is None:
            apparent = max(abs(self.svg_q_min_mvar), abs(self.svg_q_max_mvar), 1e-12)
        return SvgCapability(self.svg_q_min_mvar, self.svg_q_max_mvar, apparent)

    def wind_q_over_p_limit(self, bus: str) -> float | None:
        if self.wind_q_abs_over_p_max is None:
            return None
        return self.wind_q_abs_over_p_max.get(bus)

    def wind_reactive_capability(self, bus: str) -> WindReactiveCapability:
        return WindReactiveCapability(
            self.wind_capacity_mva[bus],
            self.wind_q_over_p_limit(bus),
            None if self.wind_q_abs_max_mvar is None else self.wind_q_abs_max_mvar[bus],
        )

    def pv_can_control_reactive(self, bus: str) -> bool:
        if self.pv_reactive_enabled is None:
            return True
        return bool(self.pv_reactive_enabled.get(bus, False))


@dataclass(frozen=True)
class ModelAssumptions:
    dt_hours: float = 0.25
    pf_min: float = 0.90
    pf_dispatch_target: float = 0.92
    no_reverse_margin_mw: float = 0.15
    terminal_energy_tolerance_mwh: float = 0.05
    curtailment_cost_cny_per_mwh: float = 520.0
    storage_degradation_cny_per_mwh: float = 70.0
    loss_value_cny_per_mwh: float = 650.0
    voltage_deviation_cost_cny_per_pu2h: float = 50.0
    local_import_ramp_cost_cny_per_mw: float = 12.0
    cluster_peak_cost_cny_per_mw: float = 220.0
    cluster_ramp_cost_cny_per_mw: float = 18.0
    polygon_sides: int = 16
    square_tangent_points: int = 7


@dataclass(frozen=True)
class ProjectCase:
    time_hours: np.ndarray
    price_cny_per_mwh: np.ndarray
    microgrids: List[MicrogridData]
    assumptions: ModelAssumptions
    cluster_import_limit_mw: float
    dataset_id: str | None = None
    dataset_revision: str | None = None
    dataset_sha256: str | None = None
    profile_kind: str | None = None
    # Planning-only margins; the executor retains the physical Storage envelope.
    storage_reserves: dict[str, StorageReservePlan] = field(default_factory=dict)
    reactive_plans: dict[str, tuple[ReactivePlanningRow, ...]] = field(default_factory=dict)
    storage_reachability: dict[str, StorageReachabilityInput] = field(default_factory=dict)
    storage_window_targets: dict[str, StorageWindowTarget] = field(default_factory=dict)
    joint_pq_plans: dict[str, PQPlanningInput] = field(default_factory=dict)

    @property
    def profile_start(self) -> datetime | None:
        """Captured study subtypes may supply a source time origin."""
        return None

    def __post_init__(self) -> None:
        grids = {mg.name: mg for mg in self.microgrids}
        if set(self.joint_pq_plans) - set(grids):
            raise ValueError("joint P/Q plan contains an unknown region")
        for name, item in self.joint_pq_plans.items():
            if (
                item.planning_steps != len(self.time_hours)
                or item.planning_minutes != self.assumptions.dt_hours * 60
                or not np.allclose(
                    self.time_hours,
                    self.time_hours[0]
                    + np.arange(item.planning_steps) * self.assumptions.dt_hours,
                    rtol=0,
                    atol=1e-10,
                )
                or self.reactive_plans.get(name)
                or item.initial_energy_mwh != {
                    grids[name].resource_id("storage", grids[name].storage.bus):
                        grids[name].storage.e_initial_mwh
                }
            ):
                raise ValueError(
                    "joint P/Q input must bind the exact window and replace fixed-P rows"
                )
        if set(self.storage_window_targets) - set(grids):
            raise ValueError("storage window target contains an unknown region")
        if set(self.storage_reachability) - set(grids):
            raise ValueError("storage reachability contains an unknown region")
        for name, item in self.storage_reachability.items():
            mg = grids[name]
            st = mg.storage
            if (
                item.steps != len(self.time_hours)
                or item.start_minute != float(self.time_hours[0] * 60)
                or item.planning_minutes != self.assumptions.dt_hours * 60
                or not np.allclose(
                    self.time_hours,
                    self.time_hours[0] + np.arange(item.steps) * self.assumptions.dt_hours,
                    rtol=0,
                    atol=1e-10,
                )
                or item.resource_id != mg.resource_id("storage", st.bus)
                or item.maximum_power_mw != st.p_max_mw
                or item.initial_energy_mwh != st.e_initial_mwh
                or item.minimum_energy_mwh != st.e_min_mwh
                or item.maximum_energy_mwh != st.e_max_mwh
                or item.terminal_energy_mwh != st.terminal_energy_mwh
                or item.terminal_tolerance_mwh != self.assumptions.terminal_energy_tolerance_mwh
                or item.eta_charge != st.eta_charge
                or item.eta_discharge != st.eta_discharge
            ):
                raise ValueError("storage reachability must bind the exact planning window")
        if set(self.storage_reserves) - {mg.name for mg in self.microgrids} or any(
            len(plan.up_mw) != len(self.time_hours) for plan in self.storage_reserves.values()
        ):
            raise ValueError("storage reserves must match case regions and time axis")
        if set(self.reactive_plans) - {mg.name for mg in self.microgrids} or any(
            row.time_index >= len(self.time_hours)
            for rows in self.reactive_plans.values()
            for row in rows
        ):
            raise ValueError("reactive planning rows must match case regions and time axis")


def renewable_active_power_limits(
    available_mw: Dict[str, np.ndarray],
    rated_capacity_mw: Dict[str, float],
    time_steps: int,
    *,
    label: str,
) -> Dict[str, np.ndarray]:
    """校验风光有功输入并按MW额定值限幅；不修改原始预测。

    MVA变流器容量不能替代MW额定容量。高于额定值的预测允许保留作诊断，
    但可调度上界不得超过额定值；缺失、负值或非有限输入必须明确拒绝。
    """
    limits: Dict[str, np.ndarray] = {}
    for bus, available in available_mw.items():
        if bus not in rated_capacity_mw:
            raise ValueError(f"{label}:{bus} requires rated active capacity in MW")
        rated = float(rated_capacity_mw[bus])
        if not np.isfinite(rated) or rated < 0.0:
            raise ValueError(f"{label}:{bus} rated MW capacity must be finite and nonnegative")
        profile = np.asarray(available, dtype=float)
        if profile.shape != (time_steps,):
            raise ValueError(f"{label}:{bus} availability must contain {time_steps} time steps")
        if not np.all(np.isfinite(profile)) or np.any(profile < 0.0):
            raise ValueError(f"{label}:{bus} availability must be finite and nonnegative")
        limits[bus] = np.minimum(profile, rated)
    return limits
