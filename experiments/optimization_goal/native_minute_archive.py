"""Append a complete gzip member per archived minute of native execution."""

from gzip import compress
from hashlib import sha256
from pathlib import Path


class NativeMinuteArchive:
    def __init__(self, path: Path, format_name: str) -> None:
        with path.open("xb"):
            pass
        self.path = path
        self.format_name = format_name
        self._digest = sha256()
        self._records = 0

    def append(self, minute: int, record_json: str) -> None:
        if minute != self._records:
            raise ValueError("native trace steps must follow the local bridge clock")
        member = compress(record_json.encode("utf-8") + b"\n", compresslevel=1, mtime=0)
        with self.path.open("ab") as archive:
            archive.write(member)
        self._digest.update(member)
        self._records += 1

    def manifest(self) -> dict[str, str | int]:
        return {
            "format": self.format_name,
            "file": self.path.name,
            "sha256": self._digest.hexdigest(),
            "records": self._records,
        }
