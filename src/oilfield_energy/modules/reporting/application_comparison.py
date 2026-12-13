"""Summarize already recorded costs and import without running dispatch."""

from typing import SupportsFloat, cast

from oilfield_energy.modules.dispatch.contracts import OptimizationResult


def compare_results(baseline: OptimizationResult, optimized: OptimizationResult) -> dict[str, float]:
    base_cost = float(cast(SupportsFloat, baseline.cluster["economic_cost_cny"]))
    opt_cost = float(cast(SupportsFloat, optimized.cluster["economic_cost_cny"]))
    return {
        "baseline_economic_cost_cny": base_cost,
        "optimized_economic_cost_cny": opt_cost,
        "baseline_peak_import_mw": float(cast(SupportsFloat, baseline.cluster["peak_import_mw"])),
        "optimized_peak_import_mw": float(cast(SupportsFloat, optimized.cluster["peak_import_mw"])),
    }
