"""R1 assembles the exact ADMM component models without consensus penalties.

This registered legacy bridge shares CVXPY constraints and objective expressions
with the regional and cluster solvers. It is not the legacy SciPy MILP model.
"""

import json
from collections.abc import Mapping
from dataclasses import asdict
from hashlib import sha256
from math import acos, isfinite, tan
from time import perf_counter
from typing import Protocol, cast

import cvxpy as cp
import numpy as np
from cvxpy.error import SolverError
from numpy.typing import NDArray
from pydantic import BaseModel

from oilfield_energy.modules.dispatch.contracts import (
    CoordinationNetworkCalibration,
    DispatchCapabilities,
)
from oilfield_energy.modules.dispatch.contracts_coordination import ADMMConfig
from oilfield_energy.modules.studies.contracts import CommunicationConfig
from oilfield_energy.workflows.baseline_study.contracts import ConvexReferenceResult
from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase
from oilfield_energy.workflows.simulation.planning_security import resolve_security_floors

from .admm_coordination import CoordinationWorkspace, run_admm_coordination
from .cluster_projection import ClusterProjectionController
from .reference_regional import RegionalConvexController
from .source_snapshot import source_digest


def _json_value(value: object) -> object:
    if isinstance(value, np.ndarray):
        return cast(object, value.tolist())
    if isinstance(value, np.generic):
        return cast(object, value.item())
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    raise TypeError(f"unsupported reference identity value: {type(value).__name__}")


class _ScalarProblem(Protocol):
    """Narrow third-party boundary; CVXPY exposes an untyped solve overload."""

    value: float | None

    def solve(
        self,
        *,
        solver: str,
        time_limit: float,
        tol_gap_abs: float,
        tol_gap_rel: float,
        tol_feas: float,
        warm_start: bool,
        ignore_dpp: bool,
    ) -> float: ...


class _Residual(Protocol):
    def violation(self) -> NDArray[np.float64] | float: ...


def _row(variable: cp.Variable) -> tuple[float, ...]:
    value = variable.value
    if value is None:
        raise ValueError("solver returned no primal variable")
    row = tuple(map(float, value))
    if not all(isfinite(v) for v in row):
        raise ValueError("solver returned nonfinite primal variable")
    return row


class ReferenceWorkspace:
    """Exact-input repeated R1 benchmark; no rolling-input model substitution."""

    def __init__(self) -> None:
        self.identity: str | None = None
        self.problem: cp.Problem | None = None
        self.regional: list[RegionalConvexController] = []
        self.admm = CoordinationWorkspace()
        self.reuses = 0


def solve_coordination_reference(
    case: ProjectCase,
    config: ADMMConfig,
    *,
    storage_enabled: bool = True,
    calibration: Mapping[str, CoordinationNetworkCalibration] | None = None,
    compare_admm: bool = False,
    seconds: float = 3600,
    relative_gap_tolerance: float = 1e-8,
    workspace: ReferenceWorkspace | None = None,
) -> ConvexReferenceResult:
    """Use CLARABEL explicitly; return unknown/infeasible statuses without zeros.

    The comparison uses regional ADMM schedules, not cluster projected targets;
    their coupling residual is reported alongside the raw objective difference.
    A negative difference with infeasible ADMM schedules is not an optimality gap.
    """
    if not isfinite(seconds) or seconds <= 0:
        raise ValueError("positive reference budget required")
    if not isfinite(relative_gap_tolerance) or not 0 < relative_gap_tolerance < 1:
        raise ValueError("reference relative gap tolerance must be in (0, 1)")
    started = perf_counter()
    names = tuple(m.name for m in case.microgrids)
    if len(names) < 2 or len(names) != len(set(names)):
        raise ValueError("reference requires distinct regions")
    floors = resolve_security_floors(case, case.microgrids, None)
    identity = sha256(
        json.dumps(
            {
                "case": asdict(case),
                "config": asdict(config),
                "calibration": calibration,
                "storage_enabled": storage_enabled,
            },
            sort_keys=True,
            allow_nan=False,
            default=_json_value,
        ).encode()
    ).hexdigest()
    if workspace is not None and workspace.identity == identity and workspace.problem is not None:
        regional, problem = workspace.regional, workspace.problem
        constraints = list(problem.constraints)
        workspace.reuses += 1
    else:
        regional = [
            RegionalConvexController(
                case,
                m,
                config,
                loss_calibration=calibration[m.name] if calibration else None,
                p_grid_security_floor_mw=floors[m.name],
                capabilities=DispatchCapabilities(storage_enabled=storage_enabled),
            )
            for m in case.microgrids
        ]
        cluster = ClusterProjectionController(case, case.microgrids, config, floors)
        constraints = list(cluster.problem.constraints)
        for i, local in enumerate(regional):
            constraints.extend(local.autonomous_problem.constraints)
            constraints.extend(
                (cluster.z_p[i, :] == local.p_grid, cluster.z_q[i, :] == local.q_grid)
            )
        objective = (
            sum((c.local_cost_expression for c in regional), cp.Constant(0.0))
            + cluster.coordination_cost_expression
        )
        problem = cp.Problem(cp.Minimize(objective), constraints)
        if workspace is not None:
            workspace.identity, workspace.problem, workspace.regional = (
                identity,
                problem,
                regional,
            )
            workspace.admm = CoordinationWorkspace()
    numerical = cast(_ScalarProblem, problem)
    error = ""
    try:
        numerical.solve(
            solver="CLARABEL",
            time_limit=max(1e-9, seconds - (perf_counter() - started)),
            tol_gap_abs=1e-7,
            tol_gap_rel=relative_gap_tolerance,
            tol_feas=1e-8,
            warm_start=True,
            # R1 caches only an identical input, never varying parameters. Folding
            # fixed parameters avoids the parameter-by-variable tensor created by
            # DPP for long network windows, without changing any model expression.
            # CVXPY's supported ignore_dpp option retains the same conic problem.
            ignore_dpp=True,
        )
    except SolverError as exc:
        error = str(exc)
    result = ConvexReferenceResult(
        model=config.network_model,
        solver="CLARABEL",
        solver_relative_gap_tolerance=relative_gap_tolerance,
        admm_iteration_limit=config.max_iterations if compare_admm else None,
        status="unknown" if error else str(problem.status),
        elapsed_seconds=perf_counter() - started,
        regions=names,
        input_sha256=sha256(
            json.dumps(
                {
                    "case": asdict(case),
                    "config": asdict(config),
                    "calibration": calibration,
                    "storage_enabled": storage_enabled,
                },
                sort_keys=True,
                allow_nan=False,
                default=_json_value,
            ).encode()
        ).hexdigest(),
        source_sha256=source_digest(),
        reason=error,
    )
    if error or problem.status not in {cp.OPTIMAL, cp.OPTIMAL_INACCURATE}:
        # A failed cached solve can leave the previous primal/status on CVXPY.
        # Never report that stale solution as the current result or reuse it again.
        if workspace is not None:
            workspace.identity = None
            workspace.problem = None
            workspace.regional = []
            workspace.admm = CoordinationWorkspace()
        return result
    value = numerical.value
    if value is None or not isfinite(value):
        raise ValueError("solver returned no finite objective")
    residual = max(float(np.max(cast(_Residual, c).violation())) for c in constraints)
    result = result.model_copy(
        update={
            "objective_cny": value,
            "maximum_constraint_residual": residual,
            "p_grid_mw": tuple(_row(c.p_grid) for c in regional),
            "q_grid_mvar": tuple(_row(c.q_grid) for c in regional),
            "energy_mwh": tuple(_row(c.energy) for c in regional),
        }
    )
    if compare_admm:
        comparison_started = perf_counter()
        if workspace is not None:
            workspace.admm.begin_job()
        admm = run_admm_coordination(
            case,
            names,
            admm_config=config,
            communication_config=CommunicationConfig(),
            loss_calibration=calibration,
            p_grid_security_floors_mw=floors,
            storage_enabled=storage_enabled,
            workspace=workspace.admm if workspace is not None else None,
        )
        if set(admm.schedules) != set(names) or admm.network_model != config.network_model:
            raise ValueError("ADMM region/model identity differs from reference")
        p = np.sum([admm.schedules[n].p_grid_mw for n in names], axis=0)
        q = np.sum([admm.schedules[n].q_grid_mvar for n in names], axis=0)
        cost = sum(admm.schedules[n].local_objective_cny for n in names)
        cost += case.assumptions.cluster_peak_cost_cny_per_mw * max(0.0, float(np.max(p)))
        cost += case.assumptions.cluster_ramp_cost_cny_per_mw * float(np.sum(np.abs(np.diff(p))))
        margin = np.asarray(config.aggregate_pf_margin_mvar or (0.0,) * len(p))
        coupling = max(
            0.0,
            float(np.max(p - case.cluster_import_limit_mw)),
            float(np.max(np.abs(q) + margin - tan(acos(config.aggregate_pf_target)) * p)),
        )
        result = result.model_copy(
            update={
                "admm_converged": admm.converged,
                "admm_elapsed_seconds": perf_counter() - comparison_started,
                "admm_objective_cny": cost,
                "admm_cluster_residual": coupling,
                "objective_difference_cny": cost - value,
            }
        )
    return ConvexReferenceResult.model_validate(result.model_dump())
