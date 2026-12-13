"""Bind the current authoritative numerical solvers for simulation reference runs."""

from ...kernel.observability import ExecutionObserver
from ...modules.dispatch.contracts import ComputationQualityPolicy, OptimizationResult
from ...workflows.simulation.contracts import SolverFormulation
from ...workflows.simulation.contracts_numerical import ProjectCase
from ...workflows.simulation.reference_dispatch import run_reference_dispatch as _run_dispatch
from .reference_highs import solve_case
from .reference_scip import solve_case_ac_consistent


def run_reference_dispatch(
    case: ProjectCase,
    names: list[str],
    *,
    formulation: SolverFormulation,
    storage_enabled: bool,
    time_limit_seconds: float,
    cluster_coordination: bool = False,
    quality_policy: ComputationQualityPolicy | None = None,
    trace: ExecutionObserver | None = None,
    source: str = "reference",
) -> tuple[OptimizationResult, dict[str, object]]:
    return _run_dispatch(
        case,
        names,
        legacy_solver=solve_case,
        ac_solver=solve_case_ac_consistent,
        formulation=formulation,
        storage_enabled=storage_enabled,
        time_limit_seconds=time_limit_seconds,
        cluster_coordination=cluster_coordination,
        quality_policy=quality_policy,
        trace=trace,
        source=source,
    )
