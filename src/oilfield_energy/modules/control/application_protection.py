"""Project a retained protection cap without relaxing the safety requirement."""

from dataclasses import dataclass
from math import isfinite
from numbers import Integral

from .contracts_protection import ProtectionTarget


def project_protection_target(
    required_cap_mw: float, minimum_mw: float, maximum_mw: float
) -> ProtectionTarget:
    """Use the minimum legal injection if the original cap is unattainable.

    This only constructs a candidate. P/Q coupling, permissions, command
    freshness and device acceptance still belong to the command controller.
    """
    if (
        any(
            isinstance(v, bool) or not isfinite(v) or v < 0
            for v in (required_cap_mw, minimum_mw, maximum_mw)
        )
        or minimum_mw > maximum_mw
    ):
        raise ValueError("protection requires finite nonnegative MW and ordered bounds")
    return ProtectionTarget(
        required_cap_mw=required_cap_mw,
        minimum_mw=minimum_mw,
        maximum_mw=maximum_mw,
        target_mw=min(maximum_mw, max(minimum_mw, required_cap_mw)),
        capability_shortfall_mw=max(0.0, minimum_mw - required_cap_mw),
    )


@dataclass
class HardCapReleaseGuard:
    """仅在反事实PCC连续处于释放阈值之上时允许解锁。"""

    hysteresis_mw: float
    confirmation_cycles: int
    confirmation_count: int = 0

    def __post_init__(self) -> None:
        if not isfinite(self.hysteresis_mw) or self.hysteresis_mw < 0.0:
            raise ValueError("hysteresis_mw must be nonnegative and finite")
        if (
            isinstance(self.confirmation_cycles, bool)
            or not isinstance(self.confirmation_cycles, Integral)
            or self.confirmation_cycles <= 0
        ):
            raise ValueError("confirmation_cycles must be positive")

    def reset(self) -> None:
        self.confirmation_count = 0

    def observe(self, counterfactual_pcc_mw: float, protection_margin_mw: float) -> bool:
        if not isfinite(counterfactual_pcc_mw) or not isfinite(protection_margin_mw):
            self.reset()
            return False
        release_floor = protection_margin_mw + self.hysteresis_mw
        if counterfactual_pcc_mw >= release_floor:
            self.confirmation_count += 1
        else:
            self.reset()
        return self.confirmation_count >= self.confirmation_cycles
