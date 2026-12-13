"""Select the planning limits from the exact prepared case."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from oilfield_energy.modules.dispatch.api import assess_dispatch_result
from oilfield_energy.modules.dispatch.contracts import (
    DispatchAssessment,
    OptimizationResult,
    RegionalDispatchLimits,
)

if TYPE_CHECKING:
    from .contracts_numerical import ProjectCase


def validate_dispatch_result(
    case: ProjectCase,
    result: OptimizationResult,
    microgrid_names: Sequence[str],
    tolerance: float = 2e-5,
) -> DispatchAssessment:
    lookup = {grid.name: grid for grid in case.microgrids}
    region_limits: list[tuple[str, RegionalDispatchLimits]] = []
    for name in microgrid_names:
        grid = lookup[name]
        limits = RegionalDispatchLimits(
            p_grid_min_mw=grid.p_grid_min_mw,
            voltage_min_pu=grid.voltage_min_pu,
            voltage_max_pu=grid.voltage_max_pu,
            storage_e_min_mwh=grid.storage.e_min_mwh,
            storage_e_max_mwh=grid.storage.e_max_mwh,
        )
        region_limits.append((name, limits))
    return assess_dispatch_result(
        result,
        region_limits,
        no_reverse_margin_mw=case.assumptions.no_reverse_margin_mw,
        minimum_power_factor=case.assumptions.pf_min,
        cluster_import_limit_mw=case.cluster_import_limit_mw,
        tolerance=tolerance,
    )
