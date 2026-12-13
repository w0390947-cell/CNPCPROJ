"""Compatibility import for the source workbook audit report."""

from oilfield_energy.bootstrap.adapters.field_audit_report import (
    write_field_data_audit as write_field_data_audit,
)

__all__ = ["write_field_data_audit"]
