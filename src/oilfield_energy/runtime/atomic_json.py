"""Publish a UTF-8 JSON document by replacing it within its own directory."""

import json
import os
import tempfile
import time
from pathlib import Path


def read_published_bytes(path: Path) -> bytes:
    """Read a complete snapshot, allowing a concurrent Windows replacement to finish."""
    for attempt in range(1, 8):
        try:
            return path.read_bytes()
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(0.01 * attempt)
    return path.read_bytes()


def write_atomic_json(path: Path, payload: object, *, compact: bool = False) -> None:
    """Replace the target only after encoding the complete document."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix="", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(
                payload,
                stream,
                ensure_ascii=False,
                indent=None if compact else 2,
                separators=(",", ":") if compact else None,
                allow_nan=False,
            )
        # Windows readers may briefly hold a handle without delete sharing.
        for attempt in range(8):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                if os.name != "nt" or attempt == 7:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
