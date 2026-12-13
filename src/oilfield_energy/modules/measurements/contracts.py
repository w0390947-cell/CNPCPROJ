"""Immutable dataset contracts; captured payload bytes require engine validation."""

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .contracts_d5000 import (
    ActivePowerUnit as ActivePowerUnit,
)
from .contracts_d5000 import (
    D5000ActivePointDefinition as D5000ActivePointDefinition,
)
from .contracts_d5000 import (
    D5000CommandAcknowledgement as D5000CommandAcknowledgement,
)
from .contracts_d5000 import (
    D5000Measurement as D5000Measurement,
)
from .contracts_d5000 import (
    D5000Quality as D5000Quality,
)
from .contracts_d5000 import (
    MeasurementDirection as MeasurementDirection,
)
from .contracts_d5000 import (
    NormalizedPccMeasurement as NormalizedPccMeasurement,
)
from .contracts_workbooks import (
    AssetKind as AssetKind,
)
from .contracts_workbooks import (
    ControlCapability as ControlCapability,
)
from .contracts_workbooks import (
    DataIssue as DataIssue,
)
from .contracts_workbooks import (
    DataQualityReport as DataQualityReport,
)
from .contracts_workbooks import (
    DataSeverity as DataSeverity,
)
from .contracts_workbooks import (
    FieldAssetRegistry as FieldAssetRegistry,
)
from .contracts_workbooks import (
    FieldRegion as FieldRegion,
)
from .contracts_workbooks import (
    LoadHistorySheet as LoadHistorySheet,
)
from .contracts_workbooks import (
    LoadHistoryWorkbook as LoadHistoryWorkbook,
)
from .contracts_workbooks import (
    RenewableAsset as RenewableAsset,
)
from .contracts_workbooks import (
    ShortCircuitBusRecord as ShortCircuitBusRecord,
)
from .contracts_workbooks import (
    ShortCircuitWorkbook as ShortCircuitWorkbook,
)

FileRole = Literal[
    "network",
    "devices",
    "point_mapping",
    "operating_modes",
    "settings",
    "measurements",
    "attachment",
]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")]
Nonempty = Annotated[str, Field(min_length=1)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class FileReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    file_id: Identifier
    role: FileRole
    path: Nonempty
    version: Nonempty
    sha256: Digest | None = None


class DatasetManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: Literal["field-dataset-v1"]
    dataset_id: Identifier
    revision: Nonempty
    source: Nonempty
    synthetic: bool
    files: tuple[FileReference, ...]


@dataclass(frozen=True)
class CapturedFile:
    reference: FileReference
    content: bytes
    sha256: str


@dataclass(frozen=True)
class CapturedDataset:
    manifest: DatasetManifest
    original_manifest: bytes
    files: tuple[CapturedFile, ...]


class DatasetError(ValueError):
    """Invalid or incomplete dataset; never replaced by synthetic input."""
