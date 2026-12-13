"""不依赖 Excel/COM 的最小只读 OOXML 工作簿读取器。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

CellValue = str | int | float | bool | None


@dataclass(frozen=True)
class XlsxLimits:
    compressed_bytes: int = 32 * 1024 * 1024
    expanded_bytes: int = 128 * 1024 * 1024
    part_bytes: int = 32 * 1024 * 1024
    parts: int = 512

    def __post_init__(self) -> None:
        if any(type(limit) is not int or limit <= 0 for limit in (
            self.compressed_bytes, self.expanded_bytes, self.part_bytes, self.parts,
        )):
            raise ValueError("workbook limits must be positive integers")


@dataclass(frozen=True)
class RawWorksheet:
    name: str
    rows: tuple[dict[str, CellValue], ...]


class _NoDtdTree(ET.TreeBuilder):
    def doctype(self, _name: str, _public_id: str | None, _system_id: str | None) -> None:
        raise ValueError("document type declarations are not supported in workbook XML")


def _read_xml(archive: ZipFile, part: str, limits: XlsxLimits) -> ET.Element:
    with archive.open(part) as stream:
        data = stream.read(limits.part_bytes + 1)
    if len(data) > limits.part_bytes:
        raise ValueError("workbook XML part exceeds the supported byte limit")
    return ET.fromstring(data, parser=ET.XMLParser(target=_NoDtdTree()))


def _tag(namespace: str, local_name: str) -> str:
    return f"{{{namespace}}}{local_name}"


def _resolve_workbook_target(target: str) -> str:
    normalized = target.replace("\\", "/")
    path = PurePosixPath(normalized.lstrip("/")) if normalized.startswith("/") else PurePosixPath("xl") / normalized
    if not path.parts or path.parts[0] != "xl" or ".." in path.parts:
        raise ValueError("worksheet must reference a part inside the workbook")
    return path.as_posix()


def _shared_strings(archive: ZipFile, limits: XlsxLimits) -> tuple[str, ...]:
    if "xl/sharedStrings.xml" not in archive.namelist():
        return ()
    root = _read_xml(archive, "xl/sharedStrings.xml", limits)
    return tuple(
        "".join(node.text or "" for node in item.iter(_tag(_MAIN, "t")))
        for item in root
    )


def _cell_value(cell: ET.Element, shared: tuple[str, ...]) -> CellValue:
    kind = cell.attrib.get("t")
    if kind == "inlineStr":
        return "".join(node.text or "" for node in cell.iter(_tag(_MAIN, "t")))
    value = cell.find(_tag(_MAIN, "v"))
    if value is None or value.text is None:
        return None
    raw = value.text
    if kind == "s":
        return shared[int(raw)]
    if kind == "b":
        return raw == "1"
    if kind in {"str", "e"}:
        return raw
    try:
        number = float(raw)
    except ValueError:
        return raw
    return int(number) if number.is_integer() else number


def read_xlsx(path: str | Path, *, limits: XlsxLimits = XlsxLimits()) -> tuple[RawWorksheet, ...]:
    """读取工作表缓存值；不求值公式，也不会修改源文件。"""
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(source)
    if source.stat().st_size > limits.compressed_bytes:
        raise ValueError("workbook exceeds the supported compressed byte limit")
    try:
        archive = ZipFile(source)
    except BadZipFile as exc:
        raise ValueError(f"not a valid .xlsx workbook: {source}") from exc
    with archive:
        parts = archive.infolist()
        if len(parts) > limits.parts or len({part.filename for part in parts}) != len(parts):
            raise ValueError("workbook part count or identity is invalid")
        if sum(part.file_size for part in parts) > limits.expanded_bytes:
            raise ValueError("workbook exceeds the supported expanded byte limit")
        if any(part.file_size > limits.part_bytes for part in parts):
            raise ValueError("workbook part exceeds the supported byte limit")
        shared = _shared_strings(archive, limits)
        relations_root = _read_xml(archive, "xl/_rels/workbook.xml.rels", limits)
        relations = {
            node.attrib["Id"]: node.attrib["Target"]
            for node in relations_root.findall(_tag(_PKG_REL, "Relationship"))
            if node.attrib.get("TargetMode", "Internal") == "Internal"
        }
        workbook = _read_xml(archive, "xl/workbook.xml", limits)
        sheets_element = workbook.find(_tag(_MAIN, "sheets"))
        if sheets_element is None:
            return ()
        result: list[RawWorksheet] = []
        for sheet in sheets_element:
            relation_id = sheet.attrib[_tag(_DOC_REL, "id")]
            if relation_id not in relations:
                raise ValueError("worksheet requires an internal relationship")
            target = _resolve_workbook_target(relations[relation_id])
            root = _read_xml(archive, target, limits)
            rows: list[dict[str, CellValue]] = []
            for row in root.iter(_tag(_MAIN, "row")):
                values = {
                    cell.attrib["r"]: _cell_value(cell, shared)
                    for cell in row.findall(_tag(_MAIN, "c"))
                }
                rows.append(values)
            result.append(RawWorksheet(sheet.attrib["name"], tuple(rows)))
        return tuple(result)


__all__ = ["RawWorksheet", "XlsxLimits", "read_xlsx"]
