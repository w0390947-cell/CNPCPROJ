"""Assemble the reference simulation workflows with the installed adapters."""

from datetime import datetime, timezone

from ...kernel.observability import ExecutionObserver
from ...modules.studies.api import validate_scenario_events
from ...workflows.simulation.application_reference import (
    ClusterReferencePorts,
    SingleReferencePorts,
    run_cluster_reference,
    run_single_reference,
)
from ...workflows.simulation.application_run import LiveCallback
from ...workflows.simulation.contracts import ResearchSimulationRequest
from ...workflows.simulation.contracts_numerical import ProjectCase
from ...workflows.simulation.contracts_result import SimulationResult
from ...workflows.simulation.progress import ProgressCallback
from ...workflows.simulation.scenarios import apply_physical_events
from ...workflows.single_execution.contracts import SingleInitialPreview
from .admm_coordination import run_admm_coordination
from .cluster_execution import capture_cluster_inputs, run_cluster_execution
from .project_dataset import build_synthetic_case
from .reference_dispatch import run_reference_dispatch as _solve
from .single_execution import (
    describe_single_initial,
    prepare_joint_reference,
    prepare_single_case,
    run_single_execution,
    single_execution_policy,
    verify_joint_reference,
)
from .single_provenance import capture_single_inputs


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def preview_single_initial(
    request: ResearchSimulationRequest,
    case: ProjectCase,
) -> SingleInitialPreview:
    """Evaluate the fixed startup state without preparing or dispatching a job."""
    validate_scenario_events(
        request.scenario_type.value,
        request.region,
        request.events,
        available_regions=[mg.name for mg in case.microgrids],
    )
    return describe_single_initial(
        apply_physical_events(case, request.events),
        request.region,
        storage_enabled=request.storage_enabled,
        events=request.events,
        policy=single_execution_policy(
            request.solver.single_quality_policy()
            if request.solver.quality_policy or request.solver.single_solve_seconds is not None
            else None,
            sample_step_seconds=request.sample_step_seconds,
            disturbance=request.disturbance,
        ),
        boundary=request.single_boundary,
        research=request.single_research,
    )


def run_single_reference_simulation(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None = None,
    *,
    input_case: ProjectCase | None = None,
    live_callback: LiveCallback | None = None,
    trace: ExecutionObserver | None = None,
) -> SimulationResult:
    return run_single_reference(
        request,
        progress_callback,
        input_case=input_case,
        live_callback=live_callback,
        trace=trace,
        ports=SingleReferencePorts(
            build_synthetic_case,
            _solve,
            _timestamp,
            single_execution_policy,
            prepare_single_case,
            prepare_joint_reference,
            capture_single_inputs,
            verify_joint_reference,
            run_single_execution,
        ),
    )


def run_cluster_reference_simulation(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None,
    *,
    input_case: ProjectCase | None = None,
    live_callback: LiveCallback | None = None,
    trace: ExecutionObserver | None = None,
) -> SimulationResult:
    return run_cluster_reference(
        request,
        progress_callback,
        input_case=input_case,
        live_callback=live_callback,
        trace=trace,
        ports=ClusterReferencePorts(
            build_synthetic_case,
            _solve,
            _timestamp,
            capture_cluster_inputs,
            run_admm_coordination,
            run_cluster_execution,
        ),
    )
