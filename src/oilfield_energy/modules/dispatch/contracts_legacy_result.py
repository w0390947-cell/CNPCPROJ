"""Result shared by the legacy MILP and SCIP dispatch adapters."""

from dataclasses import dataclass
from typing import TypedDict

from typing_extensions import NotRequired


@dataclass
class OptimizationResult:
    """Dispatch outcome and recorded regional/cluster outputs from either backend."""

    success: bool
    status: int
    message: str
    objective_cny: float
    solver_objective_without_constants_cny: float
    mip_gap: float | None
    microgrids: dict[str, dict[str, object]]
    cluster: dict[str, object]
    model_size: dict[str, int]


@dataclass(frozen=True)
class RegionalDispatchLimits:
    """Bounds on one region's recorded optimization trajectory."""

    p_grid_min_mw: float
    voltage_min_pu: float
    voltage_max_pu: float
    storage_e_min_mwh: float
    storage_e_max_mwh: float


class DispatchAssessment(TypedDict):
    """Planning checks for the explicit set of assessed regions."""

    solver_success: bool
    microgrids: dict[str, dict[str, bool | float]]
    cluster_import_limit_compliant: NotRequired[bool]
    passed: bool
