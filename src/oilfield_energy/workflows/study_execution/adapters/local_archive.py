"""Local single-writer archives with exclusive directories and atomic documents."""

import os
import re
import tempfile
from pathlib import Path


def _validate_component(name: str) -> None:
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(10)),
        *(f"LPT{i}" for i in range(10)),
    }
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*", name)
        or name.split(".")[0].upper() in reserved
    ):
        raise ValueError("archive name must be one portable path component")


class LocalStudyArchive:
    """No directory reuse, even after failure; use a new run location to retry.

    Atomic replacement is local-filesystem publication, not a distributed lock
    or a power-loss guarantee. An interrupted writer can leave temporary files;
    readers must require the workflow's completion marker. Output roots are
    trusted operator-selected locations, not untrusted request payloads.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._created = False

    def create(self) -> None:
        self._path.mkdir(parents=True, exist_ok=False)
        self._created = True

    def write_document(self, name: str, document: str) -> None:
        _validate_component(name)
        if not name.endswith(".json"):
            raise ValueError("study archive documents must be JSON files")
        if not self._created:
            raise RuntimeError("archive must be exclusively created before writing")
        descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=self._path)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(document)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._path / name)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def child(self, name: str) -> "LocalStudyArchive":
        _validate_component(name)
        if not self._created:
            raise RuntimeError(
                "parent archive must be created before selecting a child"
            )
        return LocalStudyArchive(self._path / name)
