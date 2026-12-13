"""Read an explicit list of per-variant inputs; paths are manifest-relative."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from oilfield_energy.workflows.baseline_study.contracts import (
    StudyComparison,
    StudyInput,
    StudyResult,
)
from oilfield_energy.workflows.paper_reporting.contracts import ComparisonTrace


class FigureTraceFiles(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    input: str
    result: str
    comparison: str


class FigureComparisonSet(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    version: Literal["paper-figure-comparison-set-v1"] = (
        "paper-figure-comparison-set-v1"
    )
    traces: tuple[FigureTraceFiles, ...] = Field(min_length=1)


def read_comparison_traces(path: Path) -> tuple[ComparisonTrace, ...]:
    manifest = FigureComparisonSet.model_validate_json(path.read_bytes())
    return tuple(
        ComparisonTrace(
            study=StudyInput.model_validate_json(
                (path.parent / row.input).read_bytes()
            ),
            result=StudyResult.model_validate_json(
                (path.parent / row.result).read_bytes()
            ),
            comparison=StudyComparison.model_validate_json(
                (path.parent / row.comparison).read_bytes()
            ),
        )
        for row in manifest.traces
    )
