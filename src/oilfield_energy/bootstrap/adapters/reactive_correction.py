"""Bind the corrective AC workflow to its installed SLSQP search."""

from collections.abc import Callable, Sequence
from typing import Protocol, cast

import numpy as np
from numpy.typing import NDArray
from scipy import optimize  # pyright: ignore[reportMissingTypeStubs]

from ...modules.grid.contracts import ResolvedNetwork
from ...modules.power_flow.contracts import NetworkSecurityLimits
from ...modules.resources.contracts import ReactiveCapability
from ...workflows.cluster_execution.reactive_correction import (
    ReactiveCorrection,
)
from ...workflows.cluster_execution.reactive_correction import (
    correct_reactive_dispatch as evaluate_correction,
)


class _SearchResult(Protocol):
    @property
    def x(self) -> NDArray[np.float64]: ...


class _Minimize(Protocol):
    def __call__(
        self,
        objective: Callable[[NDArray[np.float64]], float],
        seed: NDArray[np.float64],
        *,
        method: str,
        bounds: Sequence[tuple[float, float]],
        constraints: dict[str, str | Callable[[NDArray[np.float64]], NDArray[np.float64]]],
        options: dict[str, int | float],
    ) -> _SearchResult: ...


def _search(
    objective: Callable[[NDArray[np.float64]], float],
    seed: NDArray[np.float64],
    bounds: Sequence[tuple[float, float]],
    margins: Callable[[NDArray[np.float64]], NDArray[np.float64]],
    max_iterations: int,
) -> NDArray[np.float64]:
    # SciPy's installed public API has no type stubs.
    minimize = cast(_Minimize, optimize.minimize)  # pyright: ignore[reportUnknownMemberType]
    result = minimize(
        objective,
        seed,
        method="SLSQP",
        bounds=bounds,
        constraints={"type": "ineq", "fun": margins},
        options={"maxiter": max_iterations, "ftol": 1e-11},
    )
    return result.x


def correct_reactive_dispatch(
    network: ResolvedNetwork,
    limits: NetworkSecurityLimits,
    *,
    p_demand_mw: NDArray[np.float64],
    q_demand_before_mvar: NDArray[np.float64],
    resource_buses: Sequence[str],
    current_q: NDArray[np.float64],
    preferred_targets: NDArray[np.float64],
    capabilities: Sequence[ReactiveCapability],
    project_targets: Callable[[NDArray[np.float64]], NDArray[np.float64]],
    slack_voltage_pu: float,
    alpha: float,
    ramp_mvar: float,
    max_iterations: int = 60,
    pcc_target_mvar: float | None = None,
) -> ReactiveCorrection:
    """Certify a bounded step or keep the workflow's conservative fallback."""
    return evaluate_correction(
        network,
        limits,
        p_demand_mw=p_demand_mw,
        q_demand_before_mvar=q_demand_before_mvar,
        resource_buses=resource_buses,
        current_q=current_q,
        preferred_targets=preferred_targets,
        capabilities=capabilities,
        project_targets=project_targets,
        slack_voltage_pu=slack_voltage_pu,
        alpha=alpha,
        ramp_mvar=ramp_mvar,
        max_iterations=max_iterations,
        pcc_target_mvar=pcc_target_mvar,
        search=_search,
    )
