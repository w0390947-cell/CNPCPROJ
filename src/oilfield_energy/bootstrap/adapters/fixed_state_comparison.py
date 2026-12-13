"""Read and publish the versioned fixed-state comparison file format."""

import csv
import json
from dataclasses import asdict, fields, is_dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import cast, get_args, get_type_hints

from pydantic import TypeAdapter

from ...workflows.study_execution.api import compare_fixed_states
from ...workflows.study_execution.contracts import ComparisonRequest


def reject_unknown_record_fields(value: object, annotation: object, path: str = "request") -> None:
    """Reject typos also in existing network dataclasses (which allow extras)."""
    args = get_args(annotation)
    if is_dataclass(annotation) and isinstance(value, dict):
        names = {f.name for f in fields(annotation)}
        record = cast(dict[str, object], value)
        extra = set(record) - names
        if extra:
            raise ValueError(f"{path}: unknown fields {sorted(extra)}")
        hints: dict[str, object] = get_type_hints(annotation)
        for key, item in record.items():
            reject_unknown_record_fields(item, hints[key], f"{path}.{key}")
    elif isinstance(value, list) and args:
        for index, item in enumerate(cast(list[object], value)):
            reject_unknown_record_fields(item, args[0], f"{path}[{index}]")
    elif isinstance(value, dict):
        record = cast(dict[str, object], value)
        for candidate in args:
            if is_dataclass(candidate):
                reject_unknown_record_fields(record, candidate, path)


def read_comparison_request(path: Path) -> ComparisonRequest:
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    raw = path.read_text(encoding="utf-8-sig")
    value: object = json.loads(raw, object_pairs_hook=unique_object)
    reject_unknown_record_fields(value, ComparisonRequest)
    # Strict JSON accepts date strings and tuple arrays but rejects numeric strings/bools.
    return TypeAdapter[ComparisonRequest](ComparisonRequest).validate_json(raw, strict=True)


def encode_comparison_value(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"cannot serialize {type(value)}")


def write_comparison_outputs(
    output: Path, request: ComparisonRequest, report: dict[str, object]
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    for name, payload in (("request.json", asdict(request)), ("comparison.json", report)):
        (output / name).write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
                default=encode_comparison_value,
            ),
            encoding="utf-8",
        )
    # Always rewrite CSVs, including failed reruns, so stale success rows cannot survive.
    differences = cast(dict[str, list[dict[str, object]]] | None, report.get("differences")) or {}
    for name, fallback in (("buses", "bus_id"), ("branches", "branch_id"), ("system", "quantity")):
        rows = differences.get(name, [])
        with (output / f"{name}_comparison.csv").open(
            "w", newline="", encoding="utf-8-sig"
        ) as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]) if rows else [fallback])
            writer.writeheader()
            writer.writerows(rows)


def run_comparison_file(input_path: Path, output: Path) -> int:
    """CLI exit 0 includes converged violations; failures have nonzero status."""
    request = read_comparison_request(input_path)
    report = compare_fixed_states(request)
    write_comparison_outputs(output, request, report)
    print(f"Fixed-state comparison: {report['status']}; redispatch=False")
    print(f"Results written to: {output.resolve()}")
    return 0 if report["status"] in ("secure", "violation") else 2
