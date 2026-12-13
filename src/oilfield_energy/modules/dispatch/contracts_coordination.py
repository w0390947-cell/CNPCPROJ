"""Regional solver input and output contracts for distributed coordination."""

from dataclasses import dataclass
from math import isfinite
from typing import cast

import numpy as np
from numpy.typing import NDArray

from .contracts import ComputationQualityPolicy, EconomicCost, RenewableAccounting


@dataclass(frozen=True)
class ADMMConfig:
    rho: float = 120.0
    max_iterations: int = 200
    min_iterations: int = 4
    absolute_tolerance: float = 2e-3
    relative_tolerance: float = 2e-3
    consecutive_convergence_iterations: int = 3
    aggregate_pf_target: float = 0.95
    local_q_regularization: float = 2.0
    local_ramp_regularization: float = 12.0
    solver: str = "CLARABEL"
    quality_policy: ComputationQualityPolicy | None = None
    # Window-specific sufficient margin, Mvar, applied to both signed Q faces.
    aggregate_pf_margin_mvar: tuple[float, ...] = ()
    network_model: str = "aggregate-v1"

    def __post_init__(self) -> None:
        if self.network_model not in {"aggregate-v1", "branch-flow-socp-v1"}:
            raise ValueError("unsupported coordination network model")
        if (
            isinstance(self.aggregate_pf_target, bool)
            or not isfinite(self.aggregate_pf_target)
            or not 0 < self.aggregate_pf_target <= 1
        ):
            raise ValueError("aggregate PF target must be in (0, 1]")
        if not isinstance(cast(object, self.aggregate_pf_margin_mvar), tuple) or any(
            isinstance(v, bool) or not isfinite(v) or v < 0 for v in self.aggregate_pf_margin_mvar
        ):
            raise ValueError("aggregate PF margins must be immutable finite nonnegative Mvar")


@dataclass
class CoordinationSignal:
    p_reference_mw: NDArray[np.float64]
    q_reference_mvar: NDArray[np.float64]
    dual_p: NDArray[np.float64]
    dual_q: NDArray[np.float64]
    iteration: int


@dataclass
class RegionalSchedule:
    name: str
    p_grid_mw: NDArray[np.float64]
    q_grid_mvar: NDArray[np.float64]
    renewable_used_mw: NDArray[np.float64]
    storage_charge_mw: NDArray[np.float64]
    storage_discharge_mw: NDArray[np.float64]
    storage_energy_mwh: NDArray[np.float64]
    q_support_mvar: NDArray[np.float64]
    local_objective_cny: float
    status: str
    signal_iteration: int = -1
    used_fallback: bool = False
    economic_cost: EconomicCost | None = None
    renewable_accounting: RenewableAccounting | None = None
