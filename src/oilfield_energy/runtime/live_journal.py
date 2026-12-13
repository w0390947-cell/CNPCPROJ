"""Read and write attempt-local pages of committed JSON events."""

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal, cast
from uuid import uuid4

from pydantic import JsonValue

from .atomic_json import read_published_bytes, write_atomic_json

JournalChannel = Literal["live", "algorithm"]
JournalEvent = dict[str, JsonValue]


class LiveJournal:
    def __init__(self, session: Path, *, channel: JournalChannel = "live") -> None:
        self.stream = uuid4().hex
        self.directory = session / channel / self.stream
        self.directory.mkdir(parents=True)
        self.sequence = 0
        write_atomic_json(session / f"{channel}.json", {"stream": self.stream})

    def publish(self, event: Mapping[str, JsonValue]) -> None:
        sequence = self.sequence + 1
        write_atomic_json(self.directory / f"{sequence:08d}.json", {**event, "sequence": sequence})
        self.sequence = sequence


def read_journal(
    session: Path,
    after: int = 0,
    stream: str | None = None,
    *,
    channel: JournalChannel = "live",
    project: Callable[[JournalEvent], JournalEvent],
) -> dict[str, JsonValue]:
    manifest = session / f"{channel}.json"
    if not manifest.exists():
        return {"stream": None, "events": [], "cursor": 0, "more": False}
    current = cast(str, json.loads(read_published_bytes(manifest).decode("utf-8"))["stream"])
    if len(current) != 32 or any(char not in "0123456789abcdef" for char in current):
        raise ValueError("invalid live journal identity")
    cursor = after if stream == current else 0
    directory = session / channel / current
    events: list[JsonValue] = []
    limit = 128 if channel == "algorithm" else 32
    for sequence in range(cursor + 1, cursor + limit + 1):
        path = directory / f"{sequence:08d}.json"
        if not path.exists():
            break
        event = cast(JournalEvent, json.loads(read_published_bytes(path).decode("utf-8")))
        events.append(project(event))
        cursor = sequence
    return {
        "stream": current,
        "events": events,
        "cursor": cursor,
        "more": (directory / f"{cursor + 1:08d}.json").exists(),
    }
