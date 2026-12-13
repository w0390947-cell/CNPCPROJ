"""Compatibility imports for original dispatch analysis and export callers."""

from .bootstrap.adapters.dispatch_reports import (
    write_case_data as write_case_data,
)
from .bootstrap.adapters.dispatch_reports import (
    write_summary as write_summary,
)
from .bootstrap.adapters.dispatch_reports import (
    write_timeseries_csv as write_timeseries_csv,
)
from .modules.reporting.api import compare_results as compare_results
from .workflows.simulation.api import validate_dispatch_result as validate_result

__all__ = [
    "compare_results",
    "validate_result",
    "write_case_data",
    "write_summary",
    "write_timeseries_csv",
]
