"""Bind fleet simulation workflows to installed execution adapters."""

from datetime import datetime, timezone

from ...kernel.observability import ExecutionObserver
from ...workflows.simulation.application_cluster_fleet import run_cluster_fleet
from ...workflows.simulation.application_run import LiveCallback
from ...workflows.simulation.application_single_fleet import run_single_fleet
from ...workflows.simulation.contracts import ResearchSimulationRequest
from ...workflows.simulation.contracts_result import SimulationResult
from ...workflows.simulation.prepared_fleet import ClusterFleetProfile, FleetProfile
from ...workflows.simulation.progress import ProgressCallback
from .cluster_execution import execute_cluster_profiles
from .single_execution import execute_fleet


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_single_fleet_simulation(
    request: ResearchSimulationRequest,
    case: FleetProfile,
    progress: ProgressCallback | None,
    live: LiveCallback | None,
    trace: ExecutionObserver | None,
) -> SimulationResult:
    return run_single_fleet(
        request,
        case,
        progress,
        live,
        trace,
        execute=execute_fleet,
        timestamp=_timestamp,
    )


def run_cluster_fleet_simulation(
    request: ResearchSimulationRequest,
    profile: ClusterFleetProfile,
    progress: ProgressCallback | None,
    live: LiveCallback | None = None,
    trace: ExecutionObserver | None = None,
) -> SimulationResult:
    return run_cluster_fleet(
        request,
        profile,
        progress,
        live,
        trace,
        execute=execute_cluster_profiles,
        timestamp=_timestamp,
    )
