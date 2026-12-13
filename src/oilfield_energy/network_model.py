"""Compatibility imports and projections for the legacy MicrogridData view."""

from __future__ import annotations

from .modules.grid.api import (
    assess_n_minus_one,
    assess_network_model,
    build_legacy_network_model_v2,
    validate_legacy_network_alignment,
)
from .modules.grid.contracts import (
    BranchServiceState,
    NetworkBranchKind,
    NetworkBus,
    NetworkContingency,
    NetworkDataProvenance,
    NetworkModelError,
    NetworkModelV2,
    NetworkOperatingMode,
    NetworkPhaseModel,
    NetworkReadiness,
    NetworkSwitch,
    ResolvedBranch,
    ResolvedNetwork,
    SeriesBranch,
    ShuntCompensator,
    ShuntKind,
    ShuntOperatingPoint,
    SwitchState,
    TransformerTapChanger,
    TransformerTapPosition,
)

__all__ = [
    "BranchServiceState",
    "NetworkBranchKind",
    "NetworkBus",
    "NetworkContingency",
    "NetworkDataProvenance",
    "NetworkModelError",
    "NetworkModelV2",
    "NetworkOperatingMode",
    "NetworkPhaseModel",
    "NetworkReadiness",
    "NetworkSwitch",
    "ResolvedBranch",
    "ResolvedNetwork",
    "SeriesBranch",
    "ShuntCompensator",
    "ShuntKind",
    "ShuntOperatingPoint",
    "SwitchState",
    "TransformerTapChanger",
    "TransformerTapPosition",
    "assess_n_minus_one",
    "assess_network_model",
    "build_legacy_network_model_v2",
    "validate_legacy_network_alignment",
]
