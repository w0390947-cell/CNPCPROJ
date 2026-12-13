"""Atomically persist process status and JSON evidence in a local job session."""

from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from .atomic_json import write_atomic_json


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_write_json(path: Path, payload: object) -> None:
    # Full second-level evidence is machine-read; indenting millions of values
    # delays publication while the manager is synchronizing the finished job.
    write_atomic_json(path, payload, compact=path.name == "result.json")


def write_job_status(session_dir: Path, status: BaseModel) -> None:
    atomic_write_json(session_dir / "status.json", status.model_dump(mode="json"))
