"""Compatibility entry and composition for shared-service cluster studies.

Case construction lives separately so importing the simulation service cannot
create a service -> case builder -> service dependency cycle.
"""

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from oilfield_energy.runtime.job_budget import JobExecutionLimits
from oilfield_energy.workflows.simulation.contracts import SimulationRequest
from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase
from oilfield_energy.workflows.simulation.contracts_result import SimulationResult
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
from .managed_simulation import remaining_study_seconds, run_managed_simulation
from .prepared_study_case import freeze_prepared_study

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
    """Input bounds and one elapsed-time budget for the full batch."""

    max_input_bytes: int = 1_048_576
    max_requests: int = 64
    total_seconds: float = JobExecutionLimits().total_seconds

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or value <= 0
            for value in (self.max_input_bytes, self.max_requests)
        ):
            raise ValueError("cluster batch limits must be positive integers")
        JobExecutionLimits(total_seconds=self.total_seconds)


def _study_run(
    request: SimulationRequest,
) -> StudyRun[SimulationRequest]:
    if request.scenario_type != "cluster_coordination":
        raise ValueError(
            "cluster studies require a cluster coordination or communication fault request"
        )
    return StudyRun(request=request, request_json=request.model_dump_json())


def _study_result(result: SimulationResult) -> StudyResult[SimulationResult]:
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
    request: SimulationRequest,
    output: Path,
    *,
    input_case: ProjectCase | None = None,
    total_seconds: float = JobExecutionLimits().total_seconds,
) -> SimulationResult:
    """Preserve the supplied request/case, result identity and rejected evidence.

    Existing outputs fail before computation. Invalid scenarios create nothing.
    Computation exceptions propagate after their failure record is persisted.
    Completion and certification have separate meanings in study.json.
    """
    limits = JobExecutionLimits(total_seconds=total_seconds)
    deadline = time.monotonic() + limits.total_seconds
    run = _study_run(request)
    prepared = freeze_prepared_study(input_case) if input_case is not None else None
    if prepared is not None:
        run = StudyRun(run.request, run.request_json, {"prepared_case.json": prepared.model_dump_json()})

    def simulate(original: SimulationRequest) -> StudyResult[SimulationResult]:
        return _study_result(run_managed_simulation(original, output, deadline, prepared_case=prepared))

    return execute_study(
        run, simulate, LocalStudyArchive(output),
        authorize_completion=lambda: remaining_study_seconds(deadline),
    ).value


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
    deadline = time.monotonic() + limits.total_seconds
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
    requests = [_study_run(SimulationRequest.model_validate(row)) for row in rows]

    def simulate(case: tuple[SimulationRequest, Path]) -> StudyResult[SimulationResult]:
        request, destination = case
        return _study_result(run_managed_simulation(request, destination, deadline))

    runs = tuple(
        StudyRun((run.request, output / f"{index:04d}"), run.request_json)
        for index, run in enumerate(requests)
    )
    return execute_batch(
        runs, simulate, LocalStudyArchive(output),
        authorize_completion=lambda: remaining_study_seconds(deadline),
    )
