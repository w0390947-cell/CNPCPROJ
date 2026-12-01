# pyright: strict
"""Evidence for the same-convex-model reference, separate from AC execution."""

from typing import Literal

from pydantic import Field

from .contracts_experiment import ExperimentValue


class ConvexReferenceResult(ExperimentValue):
    version: Literal["convex-coordination-reference-v1"] = "convex-coordination-reference-v1"
    model: str
    solver: str
    # None on older artifacts means not recorded, never inferred from defaults.
    solver_relative_gap_tolerance: float | None = Field(default=None, gt=0, lt=1)
    admm_iteration_limit: int | None = Field(default=None, ge=1)
    status: str
    objective_cny: float | None = None
    maximum_constraint_residual: float | None = None
    elapsed_seconds: float = Field(ge=0)
    regions: tuple[str, ...]
    input_sha256: str
    source_sha256: str
    admm_elapsed_seconds: float | None = None
    reason: str = ""
    p_grid_mw: tuple[tuple[float, ...], ...] = ()
    q_grid_mvar: tuple[tuple[float, ...], ...] = ()
    energy_mwh: tuple[tuple[float, ...], ...] = ()
    admm_converged: bool | None = None
    admm_objective_cny: float | None = None
    admm_cluster_residual: float | None = None
    objective_difference_cny: float | None = None
    physical_execution_certified: Literal[False] = False
