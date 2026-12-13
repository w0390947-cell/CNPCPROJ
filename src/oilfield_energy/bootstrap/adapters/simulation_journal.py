"""Connect local event pages to the simulation display projection."""

from pathlib import Path

from pydantic import JsonValue

from ...runtime.live_journal import JournalChannel, read_journal
from ...workflows.simulation.api import project_display_event


def read_live(
    session: Path, after: int = 0, stream: str | None = None, *, channel: JournalChannel = "live"
) -> dict[str, JsonValue]:
    return read_journal(session, after, stream, channel=channel, project=project_display_event)
