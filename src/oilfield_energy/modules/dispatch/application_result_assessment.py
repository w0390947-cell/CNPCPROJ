"""Assess the explicitly selected dispatch result against its planning limits."""

from collections.abc import Sequence
from typing import cast

from .contracts import DispatchAssessment, OptimizationResult, RegionalDispatchLimits


def assess_dispatch_result(
    result: OptimizationResult,
    region_limits: Sequence[tuple[str, RegionalDispatchLimits]],
    *,
    no_reverse_margin_mw: float,
    minimum_power_factor: float,
    cluster_import_limit_mw: float,
    tolerance: float,
) -> DispatchAssessment:
    import numpy as np
    from numpy.typing import ArrayLike

    microgrids: dict[str, dict[str, bool | float]] = {}
    overall = bool(result.success)
    for name, limits in region_limits:
        data = result.microgrids[name]
        p_grid = np.asarray(cast(ArrayLike, data["p_grid_mw"]))
        pf = np.asarray(cast(ArrayLike, data["power_factor"]))
        voltage = np.asarray(cast(ArrayLike, data["voltage_pu"]))
        loading = np.asarray(cast(ArrayLike, data["line_loading_pu"]))
        maximum_loading = float(np.max(loading)) if loading.size else 0.0
        charge = np.asarray(cast(ArrayLike, data["storage_charge_mw"]))
        discharge = np.asarray(cast(ArrayLike, data["storage_discharge_mw"]))
        energy = np.asarray(cast(ArrayLike, data["storage_energy_mwh"]))
        security_floor = np.asarray(
            cast(ArrayLike, data.get(
                "p_grid_security_floor_mw",
                np.full(
                    p_grid.shape,
                    max(limits.p_grid_min_mw, no_reverse_margin_mw),
                ),
            )),
            dtype=float,
        )
        local: dict[str, bool | float] = {
            "no_reverse": bool(np.min(p_grid) >= no_reverse_margin_mw - tolerance),
            "planning_security_floor_compliant": bool(
                np.min(p_grid - security_floor) >= -tolerance
            ),
            "pf_compliant": bool(np.min(pf) >= minimum_power_factor - tolerance),
            "voltage_compliant": bool(
                np.min(voltage) >= limits.voltage_min_pu - tolerance
                and np.max(voltage) <= limits.voltage_max_pu + tolerance
            ),
            "line_capacity_compliant": bool(maximum_loading <= 1.0 + tolerance),
            "storage_not_simultaneous": bool(np.max(np.minimum(charge, discharge)) <= tolerance),
            "storage_energy_compliant": bool(
                np.min(energy) >= limits.storage_e_min_mwh - tolerance
                and np.max(energy) <= limits.storage_e_max_mwh + tolerance
            ),
            "minimum_pcc_import_mw": float(np.min(p_grid)),
            "minimum_planning_security_headroom_mw": float(
                np.min(p_grid - security_floor)
            ),
            "minimum_power_factor": float(np.min(pf)),
            "minimum_voltage_pu": float(np.min(voltage)),
            "maximum_voltage_pu": float(np.max(voltage)),
            "maximum_line_loading_pu": maximum_loading,
        }
        local["passed"] = all(value for value in local.values() if isinstance(value, bool))
        overall = overall and bool(local["passed"])
        microgrids[name] = local
    if len(region_limits) > 1:
        total_import = np.asarray(cast(ArrayLike, result.cluster["total_import_mw"]))
        cluster_compliant = bool(np.max(total_import) <= cluster_import_limit_mw + tolerance)
        return {
            "solver_success": result.success,
            "microgrids": microgrids,
            "cluster_import_limit_compliant": cluster_compliant,
            "passed": overall and cluster_compliant,
        }
    return {"solver_success": result.success, "microgrids": microgrids, "passed": overall}
