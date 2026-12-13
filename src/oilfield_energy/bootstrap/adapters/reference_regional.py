"""Assemble the regional convex reference with the grid resolver."""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

from ...modules.dispatch.contracts import (
    CoordinationNetworkCalibration,
    DispatchCapabilities,
    RegionalNetworkCandidate,
)
from ...modules.dispatch.contracts_coordination import ADMMConfig
from ...modules.dispatch.contracts_numerical import MicrogridData, ProjectCase
from ...modules.dispatch.convex import RegionalConvexController as _RegionalConvexController
from ...modules.grid.api import validate_legacy_network_alignment


class RegionalConvexController(_RegionalConvexController):
    """Retain the legacy controller constructor with the standard grid resolver."""

    def __init__(
        self,
        case: ProjectCase,
        microgrid: MicrogridData,
        config: ADMMConfig,
        loss_calibration: CoordinationNetworkCalibration | Mapping[str, np.ndarray] | None = None,
        p_grid_security_floor_mw: np.ndarray | None = None,
        capabilities: DispatchCapabilities | None = None,
        network_candidate: RegionalNetworkCandidate | None = None,
    ) -> None:
        super().__init__(
            case,
            microgrid,
            config,
            loss_calibration,
            p_grid_security_floor_mw,
            capabilities,
            network_candidate,
            resolve_network=validate_legacy_network_alignment,
        )
