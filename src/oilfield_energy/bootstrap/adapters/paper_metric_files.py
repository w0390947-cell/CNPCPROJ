"""Read a single metrics JSON document or newline-delimited metric records."""

import json
from pathlib import Path

from oilfield_energy.workflows.baseline_study.contracts import PaperRunMetrics


def read_metrics(path: Path) -> tuple[PaperRunMetrics, ...]:
    document = path.read_text(encoding="utf-8")
    try:
        json.loads(document)
    except json.JSONDecodeError:
        return tuple(
            PaperRunMetrics.model_validate_json(line)
            for line in document.splitlines()
            if line.strip()
        )
    return (PaperRunMetrics.model_validate_json(document),)
