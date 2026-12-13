"""Assemble one session's regional solvers and cluster projection for ADMM."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pickle import dumps

import numpy as np
from numpy.typing import NDArray

from ...modules.dispatch.contracts import (
    CoordinationNetworkCalibration,
    DispatchCapabilities,
    PlanningSecurityConfig,
    RegionalNetworkCandidate,
)
from ...modules.dispatch.contracts_coordination import ADMMConfig
from ...modules.dispatch.contracts_numerical import MicrogridData, ProjectCase
from ...modules.studies.contracts import CommunicationConfig
from ...workflows.cluster_execution.admm_coordination import run_prepared_coordination
from ...workflows.cluster_execution.contracts_coordination import ADMMResult
from .cluster_projection import ClusterProjectionController
from .reference_regional import RegionalConvexController


class CoordinationWorkspace:
    """One rolling session's bounded numerical cache; never share between threads.

    Only compiled models/solver workspaces survive. Communication epochs, duals,
    convergence history and certificates are initialized anew on every call.
    """

    def __init__(self) -> None:
        self._key: bytes | None = None
        self.builds = 0
        self.reuses = 0
        self.cross_job_reuses = 0
        self._prior_job_key: bytes | None = None
        self.controllers: dict[str, RegionalConvexController] = {}
        self.coordinator: ClusterProjectionController | None = None

    def begin_job(self) -> None:
        """Remember only state already present before this decision began."""
        self._prior_job_key = self._key

    def prepare(
        self,
        case: ProjectCase,
        microgrids: list[MicrogridData],
        config: ADMMConfig,
        capabilities: DispatchCapabilities,
        floors: Mapping[str, NDArray[np.generic]],
        losses: Mapping[str, CoordinationNetworkCalibration | Mapping[str, NDArray[np.generic]]]
        | None,
        network_candidates: Mapping[str, RegionalNetworkCandidate] | None = None,
    ) -> tuple[dict[str, RegionalConvexController], ClusterProjectionController]:
        # Retain every static field, mapping, network and input-version identity.
        # Only data refreshed by update_window is excluded. These bytes are an
        # in-memory identity, never deserialized or used as a result cache.
        static_case = replace(
            case,
            storage_reserves={},
            storage_reachability={},
            reactive_plans={
                n: tuple(replace(row, upper=0.0) for row in rows)
                for n, rows in case.reactive_plans.items()
            },
            time_hours=np.zeros(len(case.time_hours)),
            price_cny_per_mwh=np.zeros(0),
            microgrids=[
                replace(
                    mg,
                    storage=replace(
                        mg.storage,
                        e_initial_mwh=mg.storage.e_min_mwh,
                        e_terminal_mwh=None,
                    ),
                    **{
                        name: {bus: np.zeros(0) for bus in getattr(mg, name)}
                        for name in (
                            "load_p_mw",
                            "load_q_mvar",
                            "wind_available_mw",
                            "pv_available_mw",
                        )
                    },
                )
                for mg in microgrids
            ],
        )
        key = dumps(
            (
                "coordination-workspace-v3",
                static_case,
                config,
                capabilities,
                tuple(case.storage_reachability.get(m.name) for m in microgrids),
                tuple(network_candidates[m.name] for m in microgrids)
                if network_candidates
                else None,
            ),
            protocol=5,
        )
        try:
            if key != self._key or self.coordinator is None:
                controllers = {
                    mg.name: RegionalConvexController(
                        case,
                        mg,
                        config,
                        loss_calibration=losses.get(mg.name) if losses is not None else None,
                        p_grid_security_floor_mw=floors[mg.name],
                        capabilities=capabilities,
                        network_candidate=network_candidates[mg.name]
                        if network_candidates
                        else None,
                    )
                    for mg in microgrids
                }
                coordinator = ClusterProjectionController(
                    case, microgrids, config, floors, network_candidates
                )
                self.controllers, self.coordinator = controllers, coordinator
                self._key = key
                self.builds += 1
                self._prior_job_key = None
            else:
                for mg in microgrids:
                    self.controllers[mg.name].update_window(
                        case,
                        mg,
                        losses.get(mg.name) if losses is not None else None,
                        floors[mg.name],
                    )
                self.coordinator.update_window(floors)
                self.reuses += 1
                if self._prior_job_key == key:
                    self.cross_job_reuses += 1
            return self.controllers, self.coordinator
        except Exception:
            # A partially updated workspace may not be reused after bad input.
            self._key, self.coordinator = None, None
            self.controllers = {}
            raise


def run_admm_coordination(
    case: ProjectCase,
    microgrid_names: Sequence[str] | None = None,
    *,
    admm_config: ADMMConfig | None = None,
    communication_config: CommunicationConfig | None = None,
    loss_calibration: Mapping[
        str, CoordinationNetworkCalibration | Mapping[str, NDArray[np.generic]]
    ]
    | None = None,
    p_grid_security_floors_mw: Mapping[str, NDArray[np.generic]] | None = None,
    planning_security_config: PlanningSecurityConfig | None = None,
    storage_enabled: bool = True,
    workspace: CoordinationWorkspace | None = None,
    network_candidates: Mapping[str, RegionalNetworkCandidate] | None = None,
) -> ADMMResult:
    """运行逻辑隔离的区域控制器和集群协调器。

    ``loss_calibration`` accepts immutable CoordinationNetworkCalibration values
    built through dispatch.api.build_coordination_calibration. Legacy loss-only
    mappings remain supported only for regions without resolved fixed shunts.
    Missing or mismatched shunt evidence raises ValueError before coordination.
    Reference-voltage calibration does not certify AC feasibility or refresh
    after forecast changes; regional realization remains independently checked.
    """
    active_workspace = workspace or CoordinationWorkspace()
    return run_prepared_coordination(
        case,
        microgrid_names,
        admm_config=admm_config,
        communication_config=communication_config,
        loss_calibration=loss_calibration,
        p_grid_security_floors_mw=p_grid_security_floors_mw,
        planning_security_config=planning_security_config,
        storage_enabled=storage_enabled,
        prepare=active_workspace.prepare,
        network_candidates=network_candidates,
    )
