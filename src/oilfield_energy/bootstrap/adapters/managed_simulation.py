"""Compose the managed simulation worker for an offline archive entrypoint."""

import time
from pathlib import Path

from oilfield_energy.bootstrap.adapters.simulation_jobs import SimulationJobManager
from oilfield_energy.runtime.job_budget import JobExecutionLimits
from oilfield_energy.workflows.simulation.contracts import SimulationRequest
from oilfield_energy.workflows.simulation.contracts_job import JobState
from oilfield_energy.workflows.simulation.contracts_result import SimulationResult

from .prepared_study_case import FrozenPreparedStudy


def remaining_study_seconds(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("cluster study total time budget expired")
    return remaining


def run_managed_simulation(
    request: SimulationRequest, output: Path, deadline: float, *,
    prepared_case: FrozenPreparedStudy | None = None,
) -> SimulationResult:
    """Run exactly the frozen request with an owned worker and the original deadline."""
    limits = JobExecutionLimits(total_seconds=remaining_study_seconds(deadline))
    manager = SimulationJobManager(output / ".managed", execution_limits=limits)
    try:
        envelope: dict[str, object] = {
            "offline_case": prepared_case.model_dump(mode="json") if prepared_case is not None else None,
            "request": request.model_dump(mode="json"),
        }
        status = manager.create(request, research=envelope, deadline=deadline)
        while status.state in {JobState.QUEUED, JobState.RUNNING}:
            # One final status read lets the coordinator persist its timeout verdict.
            time.sleep(max(0.0, min(0.1, deadline - time.monotonic())))
            status = manager.get(status.simulation_id)
        if status.error_code == "JOB_DEADLINE_EXCEEDED":
            raise TimeoutError("cluster study total time budget expired")
        if status.error_code == "INVALID_STUDY_INPUT":
            raise ValueError(status.error_message or "cluster study input was rejected")
        if status.state is not JobState.SUCCEEDED:
            raise RuntimeError(status.error_message or f"simulation worker stopped: {status.state.value}")
        return SimulationResult.model_validate_json(manager.read_result(status.simulation_id))
    finally:
        manager.close()
