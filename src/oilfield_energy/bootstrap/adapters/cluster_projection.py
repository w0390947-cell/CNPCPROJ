"""Prepare ordered cluster limits for the numerical projection adapter."""

from collections.abc import Mapping, Sequence

import numpy as np
from numpy.typing import NDArray

from ...modules.dispatch.contracts import RegionalNetworkCandidate
from ...modules.dispatch.contracts_coordination import ADMMConfig
from ...modules.dispatch.convex import ClusterProjection
from ...workflows.simulation.contracts_numerical import MicrogridData, ProjectCase


class ClusterProjectionController(ClusterProjection):
    def __init__(
        self,
        case: ProjectCase,
        microgrids: Sequence[MicrogridData],
        config: ADMMConfig,
        p_grid_security_floors_mw: Mapping[str, NDArray[np.generic]] | None = None,
        network_candidates: Mapping[str, RegionalNetworkCandidate] | None = None,
    ) -> None:
        self.case = case
        self.microgrids = list(microgrids)
        self.p_grid_security_floors_mw = p_grid_security_floors_mw
        self.network_candidates = network_candidates
        steps = len(case.time_hours)
        assumptions = case.assumptions
        if p_grid_security_floors_mw is None:
            lower = np.vstack(
                [
                    np.full(
                        steps, max(mg.p_grid_min_mw, assumptions.no_reverse_margin_mw), dtype=float
                    )
                    for mg in self.microgrids
                ]
            )
        else:
            lower = np.vstack(
                [
                    np.asarray(p_grid_security_floors_mw[mg.name], dtype=float)
                    for mg in self.microgrids
                ]
            )
        upper = np.asarray([mg.p_grid_max_mw for mg in self.microgrids])[:, None]
        reference = None
        if network_candidates is not None:
            reference = (
                np.asarray([network_candidates[mg.name].p_mw for mg in self.microgrids]),
                np.asarray([network_candidates[mg.name].q_mvar for mg in self.microgrids]),
            )
        super().__init__(
            steps=steps,
            lower=lower,
            upper=upper,
            import_limit_mw=case.cluster_import_limit_mw,
            peak_cost_cny_per_mw=assumptions.cluster_peak_cost_cny_per_mw,
            ramp_cost_cny_per_mw=assumptions.cluster_ramp_cost_cny_per_mw,
            config=config,
            network_reference=reference,
        )

    def update_window(self, lower: Mapping[str, NDArray[np.generic]]) -> None:
        """Update floors after workspace structural validation."""
        self.lower.value = np.vstack([lower[mg.name] for mg in self.microgrids]).copy()
