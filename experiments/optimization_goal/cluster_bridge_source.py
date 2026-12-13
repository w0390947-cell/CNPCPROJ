"""Read the exact archived commands and endpoint boxes needed by a bridge."""

from dataclasses import dataclass
from hashlib import file_digest, sha256
from importlib import import_module
from itertools import islice
from pathlib import Path
from typing import cast

from pydantic import TypeAdapter

from oilfield_energy.modules.resources.contracts import DeviceBox, TubeCommand
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence

from .audit_cluster_incomers import ArchiveStream


@dataclass(frozen=True)
class ArchivedBridgeWindow:
    proof_sha256: str
    proof_context_id: str
    proof_stop: int
    opening: tuple[DeviceBox, ...]
    commands: tuple[tuple[TubeCommand, ...], ...]
    endpoints: tuple[tuple[DeviceBox, ...], ...]


def read_bridge_window(
    path: Path, start: int, stop: int, *, streamed: bool
) -> ArchivedBridgeWindow:
    """Include one lookahead forecast interval where the stored study has one."""
    if streamed:
        return _stream_window(path, start, stop)
    raw = path.read_bytes()
    archive = ClusterSafetyEvidence.model_validate_json(raw)
    old = archive.initial_continuation
    if (
        old is None
        or old.valid_until_minute is None
        or archive.domain.context_id != old.context_id
    ):
        raise ValueError(
            "archived finite continuation is missing or has a different context"
        )
    first, last = _bounds(start, stop, old.start_minute, old.valid_until_minute)
    opening = old.steps[first - 1].endpoints if first else old.initial
    return ArchivedBridgeWindow(
        sha256(raw).hexdigest(),
        old.context_id,
        old.valid_until_minute,
        opening,
        old.commands[first:last],
        tuple(step.endpoints for step in old.steps[first:last]),
    )


def _bounds(
    start: int, stop: int, archive_start: int, archive_stop: int
) -> tuple[int, int]:
    if not archive_start <= start < stop <= archive_stop:
        raise ValueError("window lies outside the archived finite continuation")
    return start - archive_start, min(stop + 1, archive_stop) - archive_start


def _stream_window(path: Path, start: int, stop: int) -> ArchivedBridgeWindow:
    stream = cast(ArchiveStream, import_module("ijson"))

    def read(prefix: str) -> object:
        with path.open("rb") as source:
            return next(stream.items(source, prefix, use_float=True))

    proof_context = read("initial_continuation.context_id")
    archive_start = read("initial_continuation.start_minute")
    archive_stop = read("initial_continuation.valid_until_minute")
    if (
        not isinstance(proof_context, str)
        or read("domain.context_id") != proof_context
        or type(archive_start) is not int
        or type(archive_stop) is not int
    ):
        raise ValueError("archived finite continuation header is invalid")
    first, last = _bounds(start, stop, archive_start, archive_stop)
    command_axis = TypeAdapter(tuple[TubeCommand, ...])
    with path.open("rb") as source:
        command_rows = stream.items(
            source, "initial_continuation.commands.item", use_float=True
        )
        commands = tuple(
            command_axis.validate_python(row)
            for row in islice(command_rows, first, last)
        )
    box_axis = TypeAdapter(tuple[DeviceBox, ...])
    with path.open("rb") as source:
        endpoint_rows = stream.items(
            source, "initial_continuation.steps.item.endpoints", use_float=True
        )
        selected = tuple(
            box_axis.validate_python(row)
            for row in islice(endpoint_rows, max(first - 1, 0), last)
        )
    if len(commands) != last - first or len(selected) != len(commands) + int(first > 0):
        raise ValueError("archived bridge slice has incomplete command or state axes")
    opening, endpoints = (
        (selected[0], selected[1:])
        if first
        else (box_axis.validate_python(read("initial_continuation.initial")), selected)
    )
    with path.open("rb") as source:
        digest = file_digest(source, "sha256").hexdigest()
    return ArchivedBridgeWindow(
        digest, proof_context, archive_stop, opening, commands, endpoints
    )
