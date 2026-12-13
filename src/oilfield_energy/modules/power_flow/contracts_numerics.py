"""Validated tolerances and fixed-power AC equation evidence."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class FlowNumerics:
    """Independent step, equation-residual and singularity tolerances (pu)."""

    voltage_step_tolerance_pu: float = 1e-10
    power_balance_tolerance_pu: float = 1e-8
    singular_voltage_pu: float = 1e-8

    def __post_init__(self) -> None:
        for value in (
            self.voltage_step_tolerance_pu,
            self.power_balance_tolerance_pu,
            self.singular_voltage_pu,
        ):
            if isinstance(value, bool) or not isfinite(value) or value <= 0:
                raise ValueError("flow numerical tolerances must be finite and positive")


@dataclass(frozen=True)
class RadialBalanceBranch:
    """Indices refer to one common bus axis; impedance is on the child side."""

    parent_index: int
    child_index: int
    impedance_pu: complex
    tap_ratio: float


@dataclass(frozen=True)
class PowerBalanceResidual:
    maximum_p_pu: float
    maximum_q_pu: float

    @property
    def maximum_pu(self) -> float:
        return max(self.maximum_p_pu, self.maximum_q_pu)


@dataclass(frozen=True)
class PointInputValidation:
    point_id: str
    source: str
    reasons: tuple[str, ...]

    @property
    def valid(self) -> bool:
        return not self.reasons


class SingularPowerVoltage(FloatingPointError):
    """A nonzero constant-power demand cannot be evaluated at this voltage."""
