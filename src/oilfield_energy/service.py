"""Compatibility exports for the simulation application and its public contracts."""

from .bootstrap.adapters.admm_coordination import run_admm_coordination as run_admm_coordination
from .bootstrap.adapters.project_dataset import build_synthetic_case as build_synthetic_case
from .bootstrap.adapters.reference_dispatch import (
    run_reference_dispatch as _solve,  # noqa: F401  # pyright: ignore[reportUnusedImport] Legacy service alias.
)
from .bootstrap.adapters.simulation import (
    preview_single_initial as preview_single_initial,
)
from .bootstrap.adapters.simulation import (
    run_simulation as run_simulation,
)
from .modules.dispatch.contracts import OptimizationResult as OptimizationResult
from .modules.studies.contracts import (
    ClusterTimeSeriesPoint as ClusterTimeSeriesPoint,
)
from .modules.studies.contracts import (
    RegionId as RegionId,
)
from .workflows.simulation.api import (
    admm_history as _admm_history,  # noqa: F401  # pyright: ignore[reportUnusedImport] Legacy result projection.
)
from .workflows.simulation.api import (
    combined_topology as _combined_topology,  # noqa: F401  # pyright: ignore[reportUnusedImport] Legacy result projection.
)
from .workflows.simulation.contracts import (
    ContractModel as ContractModel,
)
from .workflows.simulation.contracts import (
    ProgressUpdate as ProgressUpdate,
)
from .workflows.simulation.contracts import (
    RecordedScenarioType as RecordedScenarioType,
)
from .workflows.simulation.contracts import (
    ResearchSimulationRequest as ResearchSimulationRequest,
)
from .workflows.simulation.contracts import (
    ScenarioType as ScenarioType,
)
from .workflows.simulation.contracts import (
    SimulationRequest as SimulationRequest,
)
from .workflows.simulation.contracts import (
    SimulationRequestRecord as SimulationRequestRecord,
)
from .workflows.simulation.contracts import (
    SimulationStage as SimulationStage,
)
from .workflows.simulation.contracts import (
    SolverFormulation as SolverFormulation,
)
from .workflows.simulation.contracts import (
    SolverOptions as SolverOptions,
)
from .workflows.simulation.contracts_numerical import MicrogridData as MicrogridData
from .workflows.simulation.contracts_numerical import ProjectCase as ProjectCase
from .workflows.simulation.contracts_result import (
    SCHEMA_VERSION as SCHEMA_VERSION,
)
from .workflows.simulation.contracts_result import (
    SIMULATED_DATA_NOTICE as SIMULATED_DATA_NOTICE,
)
from .workflows.simulation.contracts_result import (
    SINGLE_SCHEMA_VERSIONS as SINGLE_SCHEMA_VERSIONS,
)
from .workflows.simulation.contracts_result import (
    ADMMHistoryPoint as ADMMHistoryPoint,
)
from .workflows.simulation.contracts_result import (
    CommunicationSummary as CommunicationSummary,
)
from .workflows.simulation.contracts_result import (
    ExecutiveSummary as ExecutiveSummary,
)
from .workflows.simulation.contracts_result import (
    ResearchRunIdentity as ResearchRunIdentity,
)
from .workflows.simulation.contracts_result import (
    SimulationMetadata as SimulationMetadata,
)
from .workflows.simulation.contracts_result import (
    SimulationResult as SimulationResult,
)
from .workflows.simulation.contracts_result import (
    TimeSeriesPoint as TimeSeriesPoint,
)
from .workflows.simulation.contracts_result import (
    TopologyEdge as TopologyEdge,
)
from .workflows.simulation.contracts_result import (
    TopologyNode as TopologyNode,
)
from .workflows.simulation.contracts_result import (
    ValidationItem as ValidationItem,
)
from .workflows.simulation.prepared_fleet import (
    ClusterFleetProfile as ClusterFleetProfile,
)
from .workflows.simulation.prepared_fleet import (
    FleetProfile as FleetProfile,
)
from .workflows.simulation.prepared_fleet import (
    SimulationInput as SimulationInput,
)
from .workflows.simulation.progress import ProgressCallback as ProgressCallback

__all__ = [
    "ADMMHistoryPoint", "ClusterTimeSeriesPoint", "CommunicationSummary",
    "ExecutiveSummary",
    "ProgressCallback", "ProgressUpdate", "ScenarioType",
    "SimulationMetadata", "SimulationRequest", "SimulationResult", "SimulationStage",
    "SolverFormulation", "SolverOptions", "TimeSeriesPoint", "TopologyEdge",
    "TopologyNode", "ValidationItem", "run_simulation",
]
