"""Select the declared reference solver and record its evidence."""

from collections.abc import Sequence
from contextlib import nullcontext
from typing import Protocol, TypedDict

from ...kernel.observability import ExecutionObserver
from ...modules.dispatch.contracts import ComputationQualityPolicy, OptimizationResult
from .ac_recovery import ACConsistencyResult
from .contracts import SolverFormulation
from .contracts_numerical import ProjectCase


class LegacyDispatchSolver(Protocol):
    def __call__(
        self,
        case: ProjectCase,
        names: Sequence[str],
        /,
        *,
        storage_enabled: bool,
        cluster_coordination: bool,
        time_limit_seconds: float,
        trace: ExecutionObserver | None = None,
    ) -> OptimizationResult: ...


class ACDispatchSolver(Protocol):
    def __call__(
        self,
        case: ProjectCase,
        names: Sequence[str],
        /,
        *,
        storage_enabled: bool,
        cluster_coordination: bool,
        time_limit_seconds: float,
        quality_policy: ComputationQualityPolicy | None,
        feasibility_start: bool,
        trace: ExecutionObserver | None = None,
        trace_source: str = "reference",
    ) -> ACConsistencyResult: ...


class _LegacyObservation(TypedDict, total=False):
    trace: ExecutionObserver


class _ACObservation(_LegacyObservation, total=False):
    trace_source: str


def run_reference_dispatch(
    case: ProjectCase,
    names: list[str],
    *,
    legacy_solver: LegacyDispatchSolver,
    ac_solver: ACDispatchSolver,
    formulation: SolverFormulation,
    storage_enabled: bool,
    time_limit_seconds: float,
    cluster_coordination: bool = False,
    quality_policy: ComputationQualityPolicy | None = None,
    trace: ExecutionObserver | None = None,
    source: str = "reference",
) -> tuple[OptimizationResult, dict[str, object]]:
    observation: _LegacyObservation = {"trace": trace} if trace is not None else {}
    if formulation is SolverFormulation.LEGACY_MILP:
        if trace is not None:
            trace.handoff(source, "milp", "model_inputs")
        with trace.span("milp") if trace is not None else nullcontext():
            result = legacy_solver(
                case,
                names,
                storage_enabled=storage_enabled,
                cluster_coordination=cluster_coordination,
                time_limit_seconds=time_limit_seconds,
                **observation,
            )
        return result, {
            "ac_consistency_required": False,
            "security_floor_basis": "legacy_pcc_import_lower_bound",
            "reactive_loss_basis": "legacy_lindistflow_omits_series_reactive_losses",
        }

    ac_observation: _ACObservation = (
        {"trace": trace, "trace_source": source} if trace is not None else {}
    )
    checked = ac_solver(
        case,
        names,
        storage_enabled=storage_enabled,
        cluster_coordination=cluster_coordination,
        time_limit_seconds=time_limit_seconds,
        quality_policy=quality_policy,
        feasibility_start=source == "reference",
        **ac_observation,
    )
    if not checked.passed:
        raise RuntimeError(
            f"AC consistency failed: {checked.stop_reason}; "
            f"quality evidence: {[q.model_dump() for q in checked.optimization_quality]}"
        )
    last = checked.history[(checked.selected_consistency_iteration or len(checked.history)) - 1]
    return checked.optimization, {
        "ac_consistency_required": True,
        "optimization_quality": [q.model_dump(mode="json") for q in checked.optimization_quality],
        "ac_recovery": checked.recovery.model_dump(mode="json") if checked.recovery else None,
        "ac_consistency_passed": checked.passed,
        "ac_consistency_stop_reason": checked.stop_reason,
        "ac_consistency_iterations": checked.iterations,
        "maximum_cone_relative_gap": float(last.cone_relative_gap),
        "maximum_line_p_loss_difference_mw": float(last.line_p_loss_difference_mw),
        "maximum_line_q_loss_difference_mvar": float(last.line_q_loss_difference_mvar),
        "maximum_voltage_difference_pu": float(last.voltage_difference_pu),
    }
