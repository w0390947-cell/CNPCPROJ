"""Bind local operating rules to the frozen fleet simulator and wall clock."""

from datetime import datetime, timezone

from ...workflows.simulation.application_local import run_local_rules
from ...workflows.simulation.contracts import ResearchSimulationRequest
from ...workflows.simulation.contracts_result import SimulationResult
from ...workflows.simulation.prepared_fleet import ClusterFleetProfile, FleetProfile
from ...workflows.simulation.progress import ProgressCallback
from .local_operation import run_local_operation


def run_local_simulation(
    request: ResearchSimulationRequest,
    profiles: tuple[tuple[str, FleetProfile], ...],
    revision: str,
    progress: ProgressCallback | None,
    cluster: ClusterFleetProfile | None = None,
) -> SimulationResult:
    return run_local_rules(
        request,
        profiles,
        revision,
        progress,
        cluster,
        simulate=run_local_operation,
        timestamp=lambda: datetime.now(timezone.utc).isoformat(),
    )
