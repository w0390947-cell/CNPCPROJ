"""ADMM and independent physical references retained for cluster execution."""

from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

from ...modules.dispatch.contracts import (
    ADMMIteration,
    CoordinationBudgetEvidence,
    CoordinationSnapshot,
    DispatchCapabilities,
)
from ...modules.dispatch.contracts_coordination import RegionalSchedule
from ...modules.studies.contracts import CommunicationMetrics


@dataclass
class ADMMResult:
    converged: bool
    stop_reason: str
    iterations: int
    coordination_updates: int
    schedules: dict[str, RegionalSchedule]
    p_references_mw: dict[str, NDArray[np.float64]]
    q_references_mvar: dict[str, NDArray[np.float64]]
    history: list[ADMMIteration]
    communication: CommunicationMetrics
    aggregate_import_mw: NDArray[np.float64]
    aggregate_q_mvar: NDArray[np.float64]
    # None means no complete barrier update was available, never certified.
    coordination_snapshot: CoordinationSnapshot | None = None
    capabilities: DispatchCapabilities = field(default_factory=DispatchCapabilities)
    quality_budgets: tuple[CoordinationBudgetEvidence, ...] = ()
    network_model: str = "aggregate-v1"


@dataclass
class PhysicalCoordinationReference:
    """PCC references from certified joint restoration; no ADMM convergence claim."""

    p_references_mw: dict[str, NDArray[np.float64]]
    q_references_mvar: dict[str, NDArray[np.float64]]
    history: tuple[ADMMIteration, ...] = ()
    quality_budgets: tuple[CoordinationBudgetEvidence, ...] = ()


ClusterReference = ADMMResult | PhysicalCoordinationReference
