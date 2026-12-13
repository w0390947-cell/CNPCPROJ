"""Legacy execution timing and hard-cap release configuration."""

from dataclasses import dataclass
from math import isfinite
from numbers import Integral


@dataclass(frozen=True)
class TimeScaleConfig:
    day_ahead_step_minutes: int = 15
    intraday_update_minutes: int = 15
    intraday_horizon_hours: int = 4
    device_step_minutes: int = 1
    device_time_constant_minutes: float = 2.0
    pv_device_time_constant_minutes: float = 0.25
    active_power_ramp_mw_per_minute: float = 0.65
    reactive_power_ramp_mvar_per_minute: float = 0.90
    # 硬防倒送上限不能按“一周期动作、一周期释放”振荡。以下为开发仿真值，
    # 现场值必须结合考核点误差、扫描周期和保护定值重新整定。
    hard_release_hysteresis_mw: float = 0.05
    hard_release_confirmation_cycles: int = 2

    def __post_init__(self) -> None:
        if (
            isinstance(self.device_step_minutes, bool)
            or not isinstance(self.device_step_minutes, Integral)
            or self.device_step_minutes <= 0
        ):
            raise ValueError("device_step_minutes must be a positive integer")
        for value in (
            self.device_time_constant_minutes,
            self.pv_device_time_constant_minutes,
        ):
            if isinstance(value, bool) or not isfinite(value) or value <= 0:
                raise ValueError("device time constants must be finite and positive")
        for value in (
            self.active_power_ramp_mw_per_minute,
            self.reactive_power_ramp_mvar_per_minute,
        ):
            if isinstance(value, bool) or not isfinite(value) or value < 0:
                raise ValueError("device ramps must be finite and nonnegative")
        if not isfinite(self.hard_release_hysteresis_mw) or self.hard_release_hysteresis_mw < 0.0:
            raise ValueError("hard_release_hysteresis_mw must be nonnegative")
        if (
            isinstance(self.hard_release_confirmation_cycles, bool)
            or not isinstance(self.hard_release_confirmation_cycles, Integral)
            or self.hard_release_confirmation_cycles <= 0
        ):
            raise ValueError("hard_release_confirmation_cycles must be a positive integer")
