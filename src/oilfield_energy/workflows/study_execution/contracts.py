"""Execution ports independent of a particular numerical request or solver."""

from dataclasses import dataclass, field
from typing import Generic, Literal, Mapping, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, RootModel, model_validator

from .contracts_comparison import (
    BusLoadState as BusLoadState,
)
from .contracts_comparison import (
    ComparisonRequest as ComparisonRequest,
)
from .contracts_comparison import (
    DevicePerturbation as DevicePerturbation,
)
from .contracts_comparison import (
    DeviceState as DeviceState,
)
from .contracts_comparison import (
    FixedStateSnapshot as FixedStateSnapshot,
)
from .contracts_network_scenarios import (
    NetworkScenario as NetworkScenario,
)
from .contracts_network_scenarios import (
    NetworkScenarioBatch as NetworkScenarioBatch,
)
from .contracts_network_scenarios import (
    NetworkScenarioResult as NetworkScenarioResult,
)
from .contracts_network_scenarios import (
    ScenarioStageResult as ScenarioStageResult,
)

RequestT = TypeVar("RequestT")
ResultT = TypeVar("ResultT")


class StudyPublication(BaseModel):
    """Versioned file marker; only completed results can have certification."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1] = 1
    status: Literal["running", "completed", "failed"]
    certified: bool | None = None
    documents: tuple[str, ...] = ()

    @model_validator(mode="after")
    def valid_publication(self) -> "StudyPublication":
        if self.status == "completed":
            if self.certified is None or not self.documents:
                raise ValueError(
                    "completion requires documents and an explicit certification result"
                )
        elif self.certified is not None or self.documents:
            raise ValueError("unfinished studies cannot publish documents or certification")
        return self


class StudyFailure(BaseModel):
    """Local diagnostic, never an automatically safe public HTTP response."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1] = 1
    type: str
    message: str


class BatchEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    run: str
    status: Literal["certified", "uncertified", "error"]
    type: str | None = None
    message: str | None = None


class StudyBatchManifest(RootModel[tuple[BatchEntry, ...]]):
    """Version-1 batch.json array; completion is indicated by its publication."""

    model_config = ConfigDict(frozen=True)


@dataclass(frozen=True)
class StudyRun(Generic[RequestT]):
    """Validated request and its UTF-8 JSON representation for traceability.

    Additional runner inputs require their own provenance; this record alone
    does not promise reconstruction of a caller-supplied numerical case.
    """

    request: RequestT
    request_json: str
    inputs: Mapping[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True)
class StudyResult(Generic[ResultT]):
    """Unmodified result, serialized evidence, and the engine's certification.

    A completed computation need not be certified. The workflow never infers
    certification from process completion, filenames or numerical values.
    Document names are single JSON filenames; request/study/failure/batch are
    reserved for the workflow. The runner transfers ownership of this mapping.
    """

    value: ResultT
    documents: Mapping[str, str]
    certified: bool


class StudyArchive(Protocol):
    """Exclusive, synchronous archive; create must refuse an existing location.

    write_document atomically replaces one complete UTF-8 JSON document. It
    must reject unsafe filenames. child only describes a child location; it
    does not create it. No method may overwrite a different run's archive.
    Callers use a single writer per archive. Exceptions propagate to the caller.
    """

    def create(self) -> None: ...

    def write_document(self, name: str, document: str) -> None: ...

    def child(self, name: str) -> "StudyArchive": ...
