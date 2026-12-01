"""Compatibility entry and composition for shared-service cluster studies.

Case construction lives separately so importing the simulation service cannot
create a service -> case builder -> service dependency cycle.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from oilfield_energy import service
from oilfield_energy.data import ProjectCase
from oilfield_energy.workflows.study_execution.adapters.local_archive import (
    LocalStudyArchive,
)
from oilfield_energy.workflows.study_execution.api import execute_batch, execute_study
from oilfield_energy.workflows.study_execution.contracts import StudyResult, StudyRun

from .cluster_case import (
    ClusterStudySpec,
    build_cluster_study,
    mechanism_study_spec,
    study_delivery_policy,
)

__all__ = [
    "ClusterBatchLimits",
    "ClusterStudySpec",
    "build_cluster_study",
    "mechanism_study_spec",
    "run_cluster_batch",
    "run_cluster_study",
    "study_delivery_policy",
]


@dataclass(frozen=True)
class ClusterBatchLimits:
    """Synchronous input bounds, independent of per-solver request budgets."""

    max_input_bytes: int = 1_048_576
    max_requests: int = 64

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or value <= 0
            for value in (self.max_input_bytes, self.max_requests)
        ):
            raise ValueError("cluster batch limits must be positive integers")


def _study_run(
    request: service.SimulationRequest,
) -> StudyRun[service.SimulationRequest]:
    if request.scenario_type != "cluster_coordination":
        raise ValueError(
            "cluster studies require a cluster coordination or communication fault request"
        )
    return StudyRun(request=request, request_json=request.model_dump_json())


def _simulate(
    request: service.SimulationRequest, *, input_case: ProjectCase | None = None
) -> StudyResult[service.SimulationResult]:
    result = service.run_simulation(request, input_case=input_case)
    documents = {"result.json": result.model_dump_json()}
    execution = result.cluster_execution
    if execution is not None:
        documents["cluster_execution.json"] = execution.model_dump_json()
    return StudyResult(
        value=result,
        documents=documents,
        certified=execution is not None and execution.status == "passed",
    )


def run_cluster_study(
    request: service.SimulationRequest,
    output: Path,
    *,
    input_case: ProjectCase | None = None,
) -> service.SimulationResult:
    """Preserve the supplied request/case, result identity and rejected evidence.

    Existing outputs fail before computation. Invalid scenarios create nothing.
    Computation exceptions propagate after their failure record is persisted.
    Completion and certification have separate meanings in study.json.
    """
    run = _study_run(request)

    def simulate(
        original: service.SimulationRequest,
    ) -> StudyResult[service.SimulationResult]:
        return _simulate(original, input_case=input_case)

    return execute_study(run, simulate, LocalStudyArchive(output)).value


def run_cluster_batch(
    requests_file: Path,
    output: Path,
    *,
    limits: ClusterBatchLimits = ClusterBatchLimits(),
) -> bool:
    """Validate a bounded JSON array before creating output; run serially.

    Each row is an ordinary SimulationRequest, without substitutions or hidden
    synthetic-case overrides. A valid batch continues after individual errors;
    return false for any error or uncertified result. No automatic retries.
    """
    with requests_file.open("rb") as stream:
        raw = stream.read(limits.max_input_bytes + 1)
    if len(raw) > limits.max_input_bytes:
        raise ValueError("cluster batch exceeds max_input_bytes")
    payload: object = json.loads(raw)
    if not isinstance(payload, list):
        raise ValueError(
            "cluster batch requires a nonempty JSON array within max_requests"
        )
    rows = cast(list[object], payload)
    if not 1 <= len(rows) <= limits.max_requests:
        raise ValueError(
            "cluster batch requires a nonempty JSON array within max_requests"
        )
    runs = [_study_run(service.SimulationRequest.model_validate(row)) for row in rows]
    return execute_batch(runs, _simulate, LocalStudyArchive(output))
