"""山城单微网设备级确定性控制策略。

本模块实现《山城微电网控制策略逻辑》中可独立于优化器验证的控制底座：

* 无调度指令时执行风机尽发、储能分时充放电和 SVG 恒无功；
* 有调度指令时按明确优先级分解有功、无功目标；
* 基于实时设备状态计算并上送无符号可调裕度；
* 指令越限时保持原控制状态，不执行部分调节；
* 北向统一使用“发电/容性为正”的规范口径，仅在南向设备接口转换符号。

现有 MISOCP/ADMM 的 PCC ``P_grid`` 使用“受电为正”的另一套口径，因此这里故意
使用 ``controlled_active_target_mw``，避免把风储受控组合出力与 PCC 净交换功率混用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from math import isfinite
from numbers import Real
from typing import cast

from ..resources.contracts import WindReactivePolicy

SHANCHENG_POWER_TOLERANCE = 1e-9


def finite_real(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(float(value)):
        raise ValueError(f"{name} must be a finite real number")
    return float(value)


def nonnegative(name: str, value: object) -> float:
    number = finite_real(name, value)
    if number < 0.0:
        raise ValueError(f"{name} must be nonnegative")
    return number


def aware_utc(name: str, value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    if value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def northbound_active_target_to_internal(value_mw: float) -> float:
    """北向有功目标：发电为正；内部受控组合出力同号。"""
    return nonnegative("northbound active target", value_mw)


def northbound_reactive_target_to_internal(value_mvar: float) -> float:
    """北向无功目标：容性为正；内部无功同号。"""
    return finite_real("northbound reactive target", value_mvar)


def internal_wind_active_to_southbound(value_mw: float) -> float:
    """风机南向有功：发电为正。"""
    return nonnegative("internal wind active power", value_mw)


def internal_wind_reactive_to_southbound(value_mvar: float) -> float:
    """风机南向无功：容性为正、感性为负。"""
    return finite_real("internal wind reactive power", value_mvar)


def internal_storage_active_to_southbound(value_mw: float) -> float:
    """储能南向有功：放电为正、充电为负。"""
    return finite_real("internal storage active power", value_mw)


def internal_svg_reactive_to_southbound(value_mvar: float) -> float:
    """SVG 南向无功：容性为负、感性为正。"""
    return -finite_real("internal SVG reactive power", value_mvar)


class ShanchengControlMode(str, Enum):
    LOCAL = "local"
    DISPATCH_TRACKING = "dispatch_tracking"
    # Backward-compatible enum alias. New code should use DISPATCH_TRACKING.
    DISPATCH = "dispatch_tracking"
    DEGRADED_HOLD = "degraded_hold"
    OUTPUT_BLOCK = "output_block"
    RECOVERY_INHIBIT = "recovery_inhibit"


class CommandDisposition(str, Enum):
    NONE = "none"
    TRACKING = "tracking"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    DUPLICATE = "duplicate"
    STALE = "stale"
    EXPIRED = "expired"
    BLOCKED = "blocked"
    SUSPENDED = "suspended"
    SUSPENDED_EXPIRED = "suspended_expired"
    TIMED_OUT = "timed_out"
    EXITED_TO_LOCAL = "exited_to_local"


class ChannelAction(str, Enum):
    SET_TARGET = "set_target"
    ENTER_LOCAL = "enter_local"


@dataclass(frozen=True)
class SignalValidity:
    """Adapter-classified measurement quality; the domain does not guess staleness."""

    quality_good: bool = True
    fresh: bool = True

    def __post_init__(self) -> None:
        if type(self.quality_good) is not bool or type(self.fresh) is not bool:
            raise ValueError("signal validity fields must be booleans")

    @property
    def valid(self) -> bool:
        return self.quality_good and self.fresh


@dataclass(frozen=True)
class ChannelActuationFeedback:
    """Field/adapter feedback. A calculated command is never treated as acknowledged."""

    execution_known: bool = True
    last_request_id: str | None = None
    last_acknowledged_request_id: str | None = None

    def __post_init__(self) -> None:
        if type(self.execution_known) is not bool:
            raise ValueError("execution_known must be a boolean")
        for name in ("last_request_id", "last_acknowledged_request_id"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} must be None or a non-empty string")


class ActiveMarginReporting(str, Enum):
    """上送有功下调裕度口径。

    PDF 正文只上送风机下调裕度，流程图却同时计算储能下调能力，因此保留两种
    可配置口径。控制器内部始终分别报告风机和储能分量。
    """

    WIND_ONLY = "wind_only"
    WIND_AND_STORAGE = "wind_and_storage"


@dataclass(frozen=True)
class DeviceStatus:
    remote_enabled: bool = True
    faulted: bool = False

    def __post_init__(self) -> None:
        if type(self.remote_enabled) is not bool or type(self.faulted) is not bool:
            raise ValueError("device status fields must be booleans")

    @property
    def available(self) -> bool:
        return self.remote_enabled and not self.faulted


@dataclass(frozen=True)
class StorageInterlocks:
    """12 组 BMS、12 组 PCS 和 PCS 总闭锁，共 25 个闭锁量。"""

    bms_lockouts: tuple[bool, ...] = field(default_factory=lambda: (False,) * 12)
    pcs_module_lockouts: tuple[bool, ...] = field(default_factory=lambda: (False,) * 12)
    pcs_total_lockout: bool = False

    def __post_init__(self) -> None:
        if len(self.bms_lockouts) != 12:
            raise ValueError("bms_lockouts must contain exactly 12 values")
        if len(self.pcs_module_lockouts) != 12:
            raise ValueError("pcs_module_lockouts must contain exactly 12 values")
        values = self.bms_lockouts + self.pcs_module_lockouts + (self.pcs_total_lockout,)
        if any(type(value) is not bool for value in values):
            raise ValueError("storage lockout fields must be booleans")

    @property
    def any_locked(self) -> bool:
        return any(self.bms_lockouts) or any(self.pcs_module_lockouts) or self.pcs_total_lockout


@dataclass(frozen=True)
class WindTurbineTelemetry:
    name: str
    active_power_mw: float
    reactive_power_mvar: float
    available_active_power_mw: float
    rated_active_power_mw: float = 5.0
    status: DeviceStatus = field(default_factory=DeviceStatus)
    active_power_validity: SignalValidity = field(default_factory=SignalValidity)
    reactive_power_validity: SignalValidity = field(default_factory=SignalValidity)
    available_power_validity: SignalValidity = field(default_factory=SignalValidity)
    status_validity: SignalValidity = field(default_factory=SignalValidity)

    def __post_init__(self) -> None:
        if not isinstance(cast(object, self.name), str) or not self.name.strip():
            raise ValueError("wind turbine name must be non-empty")
        active = nonnegative("active_power_mw", self.active_power_mw)
        available = nonnegative("available_active_power_mw", self.available_active_power_mw)
        rated = nonnegative("rated_active_power_mw", self.rated_active_power_mw)
        finite_real("reactive_power_mvar", self.reactive_power_mvar)
        if rated <= 0.0:
            raise ValueError("rated_active_power_mw must be positive")
        if active > rated + SHANCHENG_POWER_TOLERANCE:
            raise ValueError("active_power_mw cannot exceed rated_active_power_mw")
        if available > rated + SHANCHENG_POWER_TOLERANCE:
            raise ValueError("available_active_power_mw cannot exceed rated_active_power_mw")

    @property
    def active_measurements_valid(self) -> bool:
        return all(
            (
                self.active_power_validity.valid,
                self.reactive_power_validity.valid,
                self.available_power_validity.valid,
                self.status_validity.valid,
            )
        )

    @property
    def reactive_measurements_valid(self) -> bool:
        return all(
            (
                self.active_power_validity.valid,
                self.reactive_power_validity.valid,
                self.status_validity.valid,
            )
        )


@dataclass(frozen=True)
class StorageTelemetry:
    """储能遥测；有功正值为放电，负值为充电。"""

    active_power_mw: float
    energy_mwh: float
    energy_min_mwh: float
    energy_max_mwh: float
    charge_power_max_mw: float
    discharge_power_max_mw: float
    charge_efficiency: float = 0.95
    discharge_efficiency: float = 0.95
    status: DeviceStatus = field(default_factory=DeviceStatus)
    interlocks: StorageInterlocks = field(default_factory=StorageInterlocks)
    active_power_validity: SignalValidity = field(default_factory=SignalValidity)
    energy_validity: SignalValidity = field(default_factory=SignalValidity)
    status_validity: SignalValidity = field(default_factory=SignalValidity)
    interlocks_validity: SignalValidity = field(default_factory=SignalValidity)

    def __post_init__(self) -> None:
        active = finite_real("storage.active_power_mw", self.active_power_mw)
        energy = nonnegative("storage.energy_mwh", self.energy_mwh)
        energy_min = nonnegative("storage.energy_min_mwh", self.energy_min_mwh)
        energy_max = nonnegative("storage.energy_max_mwh", self.energy_max_mwh)
        charge_max = nonnegative("storage.charge_power_max_mw", self.charge_power_max_mw)
        discharge_max = nonnegative("storage.discharge_power_max_mw", self.discharge_power_max_mw)
        eta_charge = finite_real("storage.charge_efficiency", self.charge_efficiency)
        eta_discharge = finite_real("storage.discharge_efficiency", self.discharge_efficiency)
        if energy_max <= energy_min:
            raise ValueError("storage energy_max_mwh must exceed energy_min_mwh")
        if (
            not energy_min - SHANCHENG_POWER_TOLERANCE
            <= energy
            <= energy_max + SHANCHENG_POWER_TOLERANCE
        ):
            raise ValueError("storage energy must lie within its limits")
        if not 0.0 < eta_charge <= 1.0 or not 0.0 < eta_discharge <= 1.0:
            raise ValueError("storage efficiencies must be in (0, 1]")
        if (
            active < -charge_max - SHANCHENG_POWER_TOLERANCE
            or active > discharge_max + SHANCHENG_POWER_TOLERANCE
        ):
            raise ValueError("storage active power exceeds its charge/discharge rating")

    @property
    def available(self) -> bool:
        return self.status.available and not self.interlocks.any_locked

    @property
    def active_measurements_valid(self) -> bool:
        return all(
            (
                self.active_power_validity.valid,
                self.energy_validity.valid,
                self.status_validity.valid,
                self.interlocks_validity.valid,
            )
        )


@dataclass(frozen=True)
class SvgTelemetry:
    """SVG 规范遥测；内部正值为容性、负值为感性。"""

    reactive_power_mvar: float
    status: DeviceStatus = field(default_factory=DeviceStatus)
    reactive_power_validity: SignalValidity = field(default_factory=SignalValidity)
    status_validity: SignalValidity = field(default_factory=SignalValidity)

    def __post_init__(self) -> None:
        finite_real("svg.reactive_power_mvar", self.reactive_power_mvar)

    @property
    def reactive_measurements_valid(self) -> bool:
        return self.reactive_power_validity.valid and self.status_validity.valid


@dataclass(frozen=True)
class ShanchengTelemetry:
    snapshot_id: str
    observed_at_utc: datetime
    elapsed_minutes: float
    clock_hour: float
    step_minutes: float
    wind_turbines: tuple[WindTurbineTelemetry, ...]
    storage: StorageTelemetry
    svg: SvgTelemetry
    active_actuation: ChannelActuationFeedback = field(default_factory=ChannelActuationFeedback)
    reactive_actuation: ChannelActuationFeedback = field(default_factory=ChannelActuationFeedback)

    def __post_init__(self) -> None:
        if not isinstance(cast(object, self.snapshot_id), str) or not self.snapshot_id.strip():
            raise ValueError("snapshot_id must be non-empty")
        aware_utc("observed_at_utc", self.observed_at_utc)
        elapsed = nonnegative("elapsed_minutes", self.elapsed_minutes)
        hour = finite_real("clock_hour", self.clock_hour)
        step = finite_real("step_minutes", self.step_minutes)
        if not 0.0 <= hour < 24.0:
            raise ValueError("clock_hour must be in [0, 24)")
        if step <= 0.0:
            raise ValueError("step_minutes must be positive")
        if not self.wind_turbines:
            raise ValueError("at least one wind turbine is required")
        names = [item.name for item in self.wind_turbines]
        if len(set(names)) != len(names):
            raise ValueError("wind turbine names must be unique")
        del elapsed

    @property
    def active_measurements_valid(self) -> bool:
        return (
            all(item.active_measurements_valid for item in self.wind_turbines)
            and self.storage.active_measurements_valid
        )

    @property
    def reactive_measurements_valid(self) -> bool:
        return (
            all(item.reactive_measurements_valid for item in self.wind_turbines)
            and self.svg.reactive_measurements_valid
        )


@dataclass(frozen=True)
class ActiveRequest:
    sequence: int
    action: ChannelAction
    target_mw: float | None = None

    def __post_init__(self) -> None:
        if isinstance(self.sequence, bool) or not isinstance(cast(object, self.sequence), int):
            raise ValueError("active sequence must be an integer")
        if self.sequence < 0:
            raise ValueError("active sequence must be nonnegative")
        if not isinstance(cast(object, self.action), ChannelAction):
            raise ValueError("active action must be a ChannelAction")
        if self.action is ChannelAction.SET_TARGET:
            if self.target_mw is None:
                raise ValueError("SET_TARGET requires an active target")
            northbound_active_target_to_internal(self.target_mw)
        elif self.target_mw is not None:
            raise ValueError("ENTER_LOCAL must not contain an active target")

    @property
    def fingerprint(self) -> tuple[str, float | None]:
        return self.action.value, self.target_mw


@dataclass(frozen=True)
class ReactiveRequest:
    sequence: int
    action: ChannelAction
    target_mvar: float | None = None

    def __post_init__(self) -> None:
        if isinstance(self.sequence, bool) or not isinstance(cast(object, self.sequence), int):
            raise ValueError("reactive sequence must be an integer")
        if self.sequence < 0:
            raise ValueError("reactive sequence must be nonnegative")
        if not isinstance(cast(object, self.action), ChannelAction):
            raise ValueError("reactive action must be a ChannelAction")
        if self.action is ChannelAction.SET_TARGET:
            if self.target_mvar is None:
                raise ValueError("SET_TARGET requires a reactive target")
            northbound_reactive_target_to_internal(self.target_mvar)
        elif self.target_mvar is not None:
            raise ValueError("ENTER_LOCAL must not contain a reactive target")

    @property
    def fingerprint(self) -> tuple[str, float | None]:
        return self.action.value, self.target_mvar


@dataclass(frozen=True)
class CommandEnvelope:
    """Strict domain command envelope with per-channel replay metadata."""

    source_id: str
    source_epoch: str
    message_id: str
    issued_at_utc: datetime
    valid_until_utc: datetime
    active_request: ActiveRequest | None = None
    reactive_request: ReactiveRequest | None = None

    def __post_init__(self) -> None:
        for name in ("source_id", "source_epoch", "message_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        issued = aware_utc("issued_at_utc", self.issued_at_utc)
        valid_until = aware_utc("valid_until_utc", self.valid_until_utc)
        if valid_until < issued:
            raise ValueError("valid_until_utc must not precede issued_at_utc")
        if self.active_request is None and self.reactive_request is None:
            raise ValueError("a command envelope must contain a P or Q request")

    @property
    def command_id(self) -> str:
        return self.message_id

    @property
    def controlled_active_target_mw(self) -> float | None:
        request = self.active_request
        if request is None or request.action is ChannelAction.ENTER_LOCAL:
            return None
        return request.target_mw

    @property
    def capacitive_reactive_target_mvar(self) -> float | None:
        request = self.reactive_request
        if request is None or request.action is ChannelAction.ENTER_LOCAL:
            return None
        return request.target_mvar


# Retain the public project name while exposing the envelope contract explicitly.
ShanchengDispatchCommand = CommandEnvelope


@dataclass(frozen=True)
class ShanchengControlConfig:
    local_charge_start_hour: float = 12.0
    local_charge_end_hour: float = 15.0
    local_discharge_start_hour: float = 20.0
    local_discharge_end_hour: float = 23.0
    local_charge_power_mw: float = 2.0
    local_svg_capacitive_mvar: float = 1.5
    wind_reactive_ratio: float = WindReactivePolicy.SHANCHENG.ratio
    svg_dispatch_limit_mvar: float = 1.8
    active_deadband_mw: float = 0.0
    reactive_deadband_mvar: float = 0.0
    active_timeout_minutes: float = 15.0
    reactive_timeout_minutes: float = 15.0
    command_clock_skew_tolerance_seconds: float = 0.0
    local_discharge_accounts_for_efficiency: bool = True
    allow_storage_discharge_for_upward_dispatch: bool = False
    same_message_atomic: bool = True
    require_known_actuation_feedback: bool = True
    active_margin_reporting: ActiveMarginReporting = ActiveMarginReporting.WIND_ONLY

    def __post_init__(self) -> None:
        for name in (
            "local_charge_start_hour",
            "local_charge_end_hour",
            "local_discharge_start_hour",
            "local_discharge_end_hour",
        ):
            value = finite_real(name, getattr(self, name))
            if not 0.0 <= value <= 24.0:
                raise ValueError(f"{name} must be in [0, 24]")
        if self.local_charge_start_hour >= self.local_charge_end_hour:
            raise ValueError("local charge window must not wrap midnight")
        if self.local_discharge_start_hour >= self.local_discharge_end_hour:
            raise ValueError("local discharge window must not wrap midnight")
        for name in (
            "local_charge_power_mw",
            "local_svg_capacitive_mvar",
            "wind_reactive_ratio",
            "svg_dispatch_limit_mvar",
            "active_deadband_mw",
            "reactive_deadband_mvar",
            "active_timeout_minutes",
            "reactive_timeout_minutes",
            "command_clock_skew_tolerance_seconds",
        ):
            nonnegative(name, getattr(self, name))
        if self.active_timeout_minutes <= 0.0 or self.reactive_timeout_minutes <= 0.0:
            raise ValueError("command timeouts must be positive")
        if self.local_svg_capacitive_mvar > self.svg_dispatch_limit_mvar:
            raise ValueError("local SVG setpoint cannot exceed its dispatch limit")
        boolean_values = {
            "local_discharge_accounts_for_efficiency": (
                self.local_discharge_accounts_for_efficiency
            ),
            "allow_storage_discharge_for_upward_dispatch": (
                self.allow_storage_discharge_for_upward_dispatch
            ),
            "same_message_atomic": self.same_message_atomic,
            "require_known_actuation_feedback": (self.require_known_actuation_feedback),
        }
        invalid = [name for name, value in boolean_values.items() if type(value) is not bool]
        if invalid:
            raise ValueError(f"boolean configuration required: {', '.join(invalid)}")


@dataclass(frozen=True)
class WindSetpoint:
    name: str
    active_power_mw: float | None
    reactive_power_mvar: float | None


@dataclass(frozen=True)
class ShanchengSetpoints:
    wind: tuple[WindSetpoint, ...]
    storage_active_power_mw: float | None
    storage_reactive_power_mvar: float | None
    svg_capacitive_reactive_power_mvar: float | None

    @property
    def svg_southbound_reactive_power_mvar(self) -> float | None:
        """SVG 南向接口采用容性为负。"""
        if self.svg_capacitive_reactive_power_mvar is None:
            return None
        return internal_svg_reactive_to_southbound(self.svg_capacitive_reactive_power_mvar)


@dataclass(frozen=True)
class ShanchengCapabilityReport:
    """上送值均为无符号能力幅值，内部同时保留分设备分量。"""

    active_valid: bool
    reactive_valid: bool
    joint_pq_valid: bool
    wind_active_down_mw: float
    wind_active_up_mw: float
    storage_charge_capability_mw: float
    storage_transition_down_mw: float
    storage_discharge_capability_mw: float
    dispatch_active_down_mw: float
    dispatch_active_up_mw: float
    reported_active_down_mw: float
    wind_reactive_up_mvar: float
    wind_reactive_down_mvar: float
    svg_reactive_up_mvar: float
    svg_reactive_down_mvar: float
    reactive_up_mvar: float
    reactive_down_mvar: float
    minimum_active_target_mw: float | None
    maximum_active_target_mw: float | None
    minimum_reactive_target_mvar: float | None
    maximum_reactive_target_mvar: float | None
    invalid_reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShanchengControlAlarm:
    channel: str
    code: str
    message: str
    requested_value: float | None = None
    minimum_value: float | None = None
    maximum_value: float | None = None


@dataclass(frozen=True)
class ShanchengControlDecision:
    active_mode: ShanchengControlMode
    reactive_mode: ShanchengControlMode
    active_disposition: CommandDisposition
    reactive_disposition: CommandDisposition
    active_target_mw: float | None
    reactive_target_mvar: float | None
    active_suspended_target_mw: float | None
    reactive_suspended_target_mvar: float | None
    setpoints: ShanchengSetpoints
    capabilities: ShanchengCapabilityReport
    alarms: tuple[ShanchengControlAlarm, ...] = ()
    command_id: str | None = None
