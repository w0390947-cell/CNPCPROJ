"""Read, freeze and publish the local files for a fixed field snapshot."""

import csv
import hashlib
import io
import json
from collections.abc import Iterable
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import cast
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from pydantic import TypeAdapter

from ...modules.measurements.adapters.xlsx import read_xlsx
from ...workflows.field_dataset.api import (
    build_snapshot,
    calculate_snapshot_flow,
    validate_snapshot_request,
)
from ...workflows.field_dataset.contracts_snapshot import (
    FieldSnapshotRequest,
    MeasurementRecord,
    MeasurementSource,
    SnapshotInputError,
)
from ...workflows.study_execution.contracts import FixedStateSnapshot
from .fixed_state_comparison import encode_comparison_value, reject_unknown_record_fields


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SnapshotInputError(message)


def _unique(values: Iterable[str], label: str) -> None:
    items = tuple(values)
    _require(
        all(isinstance(cast(object, item), str) and item.strip() for item in items),
        f"EMPTY_ID:{label}",
    )
    _require(len(items) == len(set(items)), f"DUPLICATE:{label}")


def read_snapshot_request(path: Path) -> FieldSnapshotRequest:
    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in items:
            _require(key not in result, f"DUPLICATE_JSON_KEY:{key}")
            result[key] = value
        return result

    raw = path.read_text(encoding="utf-8-sig")
    value: object = json.loads(raw, object_pairs_hook=pairs)
    reject_unknown_record_fields(value, FieldSnapshotRequest)
    return TypeAdapter[FieldSnapshotRequest](FieldSnapshotRequest).validate_json(raw, strict=True)


def _records(source: MeasurementSource, base: Path) -> list[MeasurementRecord]:
    _require(-1439 <= source.utc_offset_minutes <= 1439, "UTC_OFFSET_INVALID")
    _require(source.header_row >= 1, "HEADER_ROW_INVALID")
    _require(
        bool(source.good_quality.strip()) and bool(source.timestamp_format.strip()),
        "SOURCE_RULE_MISSING",
    )
    columns = (source.point_column, source.time_column, source.value_column, source.quality_column)
    _unique(columns, "source_columns")
    path = base / source.path
    data: list[tuple[int, dict[str, object]]]
    if source.format == "csv":
        rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
        _require(len(rows) >= source.header_row, f"HEADER_MISSING:{source.source_id}")
        headers = rows[source.header_row - 1]
        raw = [
            (i, row)
            for i, row in enumerate(rows[source.header_row :], source.header_row + 1)
            if any(row)
        ]
        _require(
            all(len(row) == len(headers) for _, row in raw),
            f"CSV_ROW_WIDTH_INVALID:{source.source_id}",
        )
        data = [(i, dict[str, object](zip(headers, row))) for i, row in raw]
    else:
        try:
            sheets = [s for s in read_xlsx(path) if s.name == source.sheet]
        except (KeyError, IndexError, ParseError, BadZipFile) as exc:
            raise SnapshotInputError(f"WORKBOOK_INVALID:{source.source_id}:{exc}") from exc
        _require(len(sheets) == 1, f"SHEET_NOT_FOUND:{source.sheet}")
        cells = {key: value for row in sheets[0].rows for key, value in row.items()}
        header_cells = {
            key.rstrip("0123456789"): str(value)
            for key, value in cells.items()
            if int(key.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")) == source.header_row
            and value is not None
        }
        headers = list(header_cells.values())
        indices = sorted(
            {
                int(key.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
                for key in cells
                if int(key.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")) > source.header_row
            }
        )
        data = [
            (i, {name: cells.get(f"{col}{i}") for col, name in header_cells.items()})
            for i in indices
        ]
        data = [(i, row) for i, row in data if any(v is not None for v in row.values())]
    _unique(headers, "table_headers")
    _require(set(columns).issubset(headers), f"SOURCE_COLUMNS_MISSING:{source.source_id}")
    return [
        MeasurementRecord(
            source_id=source.source_id,
            row_number=i,
            sheet=source.sheet,
            point_id=str(row[source.point_column]),
            raw_time=row[source.time_column],
            raw_value=row[source.value_column],
            quality=str(row[source.quality_column]),
        )
        for i, row in data
    ]


def build_field_snapshot(
    request: FieldSnapshotRequest,
    base: Path,
    *,
    demo: bool = False,
    audit: list[dict[str, object]] | None = None,
) -> FixedStateSnapshot:
    return build_snapshot(request, lambda source: _records(source, base), demo=demo, audit=audit)


def calculate_field_power_flow(
    request: FieldSnapshotRequest, base: Path, *, demo: bool = False
) -> dict[str, object]:
    return calculate_snapshot_flow(request, lambda source: _records(source, base), demo=demo)


def _write_json(path: Path, payload: object) -> None:
    path.write_text(
        json.dumps(
            payload, ensure_ascii=False, indent=2, allow_nan=False, default=encode_comparison_value
        ),
        encoding="utf-8",
    )


def write_snapshot_outputs(output: Path, report: dict[str, object]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    _write_json(output / "power_flow.json", report)
    _write_json(output / "snapshot.json", report.get("snapshot"))
    for name, fallback in (("buses", "bus_id"), ("branches", "branch_id"), ("system", "quantity")):
        flow = cast(dict[str, object], report.get("flow") or {})
        rows = cast(list[dict[str, object]], flow.get(name, []))
        if name == "system":
            rows = [
                dict(quantity=k, value=flow[k])
                for k in (
                    "pcc_import_mw",
                    "pcc_reactive_mvar",
                    "power_factor",
                    "loss_mw",
                    "reactive_loss_mvar",
                )
                if flow.get(k) is not None
            ]
        with (output / f"{name}.csv").open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]) if rows else [fallback])
            writer.writeheader()
            writer.writerows(rows)


def run_field_power_flow_file(
    input_path: Path, output: Path, *, demo: bool = False, at: str | None = None
) -> int:
    """Archive the exact files used plus a replayable manifest, including failed runs."""
    output.mkdir(parents=True, exist_ok=True)
    report: dict[str, object] = dict(
        status="invalid_input",
        reasons=[],
        redispatch_performed=False,
        field_acceptance_certified=False,
        snapshot=None,
        flow=None,
    )
    archived: list[dict[str, str]] = []
    try:
        original_manifest = input_path.read_bytes()
        (output / "original_manifest.json").write_bytes(original_manifest)
        request = read_snapshot_request(input_path)
        if at is not None:
            request = replace(request, at=datetime.fromisoformat(at.replace("Z", "+00:00")))
        validate_snapshot_request(request, demo)
        # Read all bytes before writing, so replaying into the same directory works.
        originals = [(s, (input_path.parent / s.path).read_bytes()) for s in request.sources]
        sources: list[MeasurementSource] = []
        (output / "inputs").mkdir(exist_ok=True)
        for index, (source, payload) in enumerate(originals):
            relative = f"inputs/source_{index}.{source.format}"
            (output / relative).write_bytes(payload)
            sources.append(replace(source, path=relative))
            archived.append(
                dict(
                    source_id=source.source_id,
                    original_path=source.path,
                    archived_path=relative,
                    sha256=hashlib.sha256(payload).hexdigest(),
                )
            )
        request = replace(request, sources=tuple(sources))
        _write_json(output / "request.json", asdict(request))
        report = calculate_field_power_flow(request, output, demo=demo)
    except (ValueError, OSError, OverflowError) as exc:
        report["reasons"] = [str(exc)]
        _write_json(output / "request.json", None)
    report["input_archives"] = archived
    write_snapshot_outputs(output, report)
    print(f"Field snapshot power flow: {report['status']}; redispatch=False")
    print(f"Results written to: {output.resolve()}")
    return 0 if report["status"] in ("secure", "violation") else 2
