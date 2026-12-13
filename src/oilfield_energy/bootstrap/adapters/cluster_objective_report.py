"""Compatibility exports for cluster objective report."""

from ...workflows.simulation.result_cluster_objectives import (
    meter_cluster_minute as _meter_minute,  # noqa: F401  # pyright: ignore[reportUnusedImport] Legacy report alias.
)
from ...workflows.simulation.result_cluster_objectives import (
    report_cluster_objectives as report_cluster_objectives,
)
