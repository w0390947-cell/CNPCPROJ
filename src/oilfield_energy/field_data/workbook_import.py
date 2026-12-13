"""Compatibility imports for the original read-only field audit entry points."""

from oilfield_energy.modules.measurements.adapters.workbook_audit import (
    audit_line_load_workbook as audit_line_load_workbook,
)
from oilfield_energy.modules.measurements.adapters.workbook_audit import (
    import_short_circuit_workbook as import_short_circuit_workbook,
)

__all__ = ["audit_line_load_workbook", "import_short_circuit_workbook"]
