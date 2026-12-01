"""Durable, bounded reads of completed simulation display events."""
from pathlib import Path
from typing import Literal
from uuid import uuid4
import json


JournalChannel = Literal["live", "algorithm"]


class LiveJournal:
    def __init__(self, session: Path, *, channel: JournalChannel = "live"):
        from .job_manager import atomic_write_json
        self.stream = uuid4().hex
        self.directory = session / channel / self.stream
        self.directory.mkdir(parents=True)
        self.sequence = 0
        atomic_write_json(session / f"{channel}.json", {"stream": self.stream})

    def publish(self, event: dict) -> None:
        from .job_manager import atomic_write_json
        sequence = self.sequence + 1
        atomic_write_json(self.directory / f"{sequence:08d}.json", {**event, "sequence": sequence})
        self.sequence = sequence


def _read_display_event(path: Path) -> dict:
    event = json.loads(path.read_text(encoding="utf-8"))
    if event.get("kind") == "initial":
        # Earlier single-grid events stored presentation fields alongside evidence.
        # Project just this event on read and leave the snapshot and its digest intact.
        record = event.get("input_record")
        if isinstance(record, dict):
            for field in ("input_basis", "dataset_id", "dataset_revision"):
                record.pop(field, None)
        domain = event.get("domain")
        if isinstance(domain, dict):
            domain.pop("bound_source", None)
    return event


def read_live(
    session: Path, after: int = 0, stream: str | None = None, *, channel: JournalChannel = "live"
) -> dict:
    manifest = session / f"{channel}.json"
    if not manifest.exists():
        return {"stream": None, "events": [], "cursor": 0, "more": False}
    current = json.loads(manifest.read_text(encoding="utf-8"))["stream"]
    if len(current) != 32 or any(c not in "0123456789abcdef" for c in current):
        raise ValueError("invalid live journal identity")
    cursor = after if stream == current else 0
    directory = session / channel / current
    events = []
    limit = 128 if channel == "algorithm" else 32
    for sequence in range(cursor + 1, cursor + limit + 1):
        path = directory / f"{sequence:08d}.json"
        if not path.exists():
            break
        events.append(_read_display_event(path))
        cursor = sequence
    return {"stream": current, "events": events, "cursor": cursor,
            "more": (directory / f"{cursor + 1:08d}.json").exists()}
