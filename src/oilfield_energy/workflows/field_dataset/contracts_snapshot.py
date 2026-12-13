"""Authorities for field measurement identities and a fixed snapshot request."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, TypedDict

from ...modules.dispatch.contracts import ResourceType
from ...modules.grid.contracts import NetworkModelV2
from ...modules.power_flow.contracts import NetworkSecurityLimits


@dataclass(frozen=True)
class MeasurementSource:
    source_id: str
    path: str
    format: Literal["csv", "xlsx"]
    point_column: str
    time_column: str
    value_column: str
    quality_column: str
    good_quality: str
    timestamp_format: str  # iso8601, excel1900, or explicit strptime format
    utc_offset_minutes: int  # applied only to naive timestamps
    sheet: str = ""
    header_row: int = 1


@dataclass(frozen=True)
class FieldDevice:
    resource_id: str
    bus_id: str
    resource_type: ResourceType
    p_min_mw: float | None = None
    p_max_mw: float | None = None
    q_min_mvar: float | None = None
    q_max_mvar: float | None = None
    s_max_mva: float | None = None


@dataclass(frozen=True)
class FieldLoad:
    load_id: str
    bus_id: str
    scope_members: tuple[str, ...]
    basis: Literal["gross_load"]


@dataclass(frozen=True)
class FieldPoint:
    point_id: str
    source_id: str
    target_kind: Literal["device", "load", "boundary"]
    target_id: str
    quantity: Literal["p", "q", "in_service", "voltage"]
    unit: Literal["W", "kW", "MW", "var", "kvar", "Mvar", "V", "kV", "pu", "bool"]
    multiplier: float
    positive_direction: Literal[
        "injection", "withdrawal", "consumption", "supply", "magnitude", "on"
    ]
    sample_kind: Literal["instantaneous"]


@dataclass(frozen=True)
class FieldSnapshotRequest:
    schema_version: Literal["field-snapshot-v1"]
    dataset_id: str
    source: str
    synthetic: bool
    inventory_complete: bool
    mapping_confirmed: bool
    metering_scopes_confirmed: bool
    network: NetworkModelV2
    operating_mode_id: str
    operating_mode_source: str
    operating_mode_valid_from: datetime
    operating_mode_valid_until: datetime
    at: datetime
    max_age_seconds: float
    max_skew_seconds: float
    sources: tuple[MeasurementSource, ...]
    devices: tuple[FieldDevice, ...]
    loads: tuple[FieldLoad, ...]
    zero_load_bus_ids: tuple[str, ...]
    points: tuple[FieldPoint, ...]
    limits: NetworkSecurityLimits


class SnapshotInputError(ValueError):
    """A missing or ambiguous input cannot be converted into a physical zero."""


class MeasurementRecord(TypedDict):
    source_id: str
    row_number: int
    sheet: str
    point_id: str
    raw_time: object
    raw_value: object
    quality: str
