"""Select a simulation path for a validated request and prepared inputs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from pydantic import JsonValue

from ...kernel.observability import ExecutionObserver
from ...modules.dispatch.contracts import ComputationQualityPolicy
from ...modules.studies.api import validate_scenario_events
from .contracts import ResearchSimulationRequest, ScenarioType, SimulationRequest
from .contracts_numerical import ProjectCase
from .contracts_result import SimulationResult
from .prepared_fleet import ClusterFleetProfile, FleetProfile, SimulationInput
from .progress import ProgressCallback
from .result_fleet_projection import (
    cluster_energy_history,
    project_storage_energy,
    single_energy_history,
    with_uncomputed_tie_flows,
)

LiveCallback = Callable[[dict[str, JsonValue]], None]


class ReferenceRun(Protocol):
    def __call__(
        self,
        request: ResearchSimulationRequest,
        progress_callback: ProgressCallback | None,
        *,
        input_case: ProjectCase | None = None,
        live_callback: LiveCallback | None = None,
        trace: ExecutionObserver | None = None,
    ) -> SimulationResult: ...


@dataclass(frozen=True)
class SimulationRuns:
    packaged_single: Callable[[str, int], FleetProfile]
    local: Callable[
        [
            ResearchSimulationRequest,
            tuple[tuple[str, FleetProfile], ...],
            str,
            ProgressCallback | None,
            ClusterFleetProfile | None,
        ],
        SimulationResult,
    ]
    single_fleet: Callable[
        [
            ResearchSimulationRequest,
            FleetProfile,
            ProgressCallback | None,
            LiveCallback | None,
            ExecutionObserver | None,
        ],
        SimulationResult,
    ]
    cluster_fleet: Callable[
        [
            ResearchSimulationRequest,
            ClusterFleetProfile,
            ProgressCallback | None,
            LiveCallback | None,
            ExecutionObserver | None,
        ],
        SimulationResult,
    ]
    single_reference: ReferenceRun
    cluster_reference: ReferenceRun
    patent_example: Callable[
        [
            ResearchSimulationRequest,
            ProgressCallback | None,
            LiveCallback | None,
            ExecutionObserver | None,
        ],
        SimulationResult,
    ]


def run_prepared_simulation(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None = None,
    *,
    input_case: SimulationInput | None = None,
    live_callback: Callable[[dict[str, JsonValue]], None] | None = None,
    trace: ExecutionObserver | None = None,
    runs: SimulationRuns,
) -> SimulationResult:
    """按场景运行优化与协调流程，并返回统一网页契约。"""
    # Replaying a stored request or an unvalidated model_copy is a new execution.
    request_type = (
        ResearchSimulationRequest
        if input_case is not None and not isinstance(request, SimulationRequest)
        else SimulationRequest
    )
    request = request_type.model_validate(request.model_dump())
    if (
        input_case is None
        and request.scenario_type is ScenarioType.SINGLE_MICROGRID
        and request.single_boundary is None
        and request.single_research is None
    ):
        input_case = runs.packaged_single(request.region, request.steps)
        request = request.model_copy(
            update={
                "solver": request.solver.model_copy(
                    update={"quality_policy": ComputationQualityPolicy().version}
                ),
            }
        )
    if isinstance(input_case, FleetProfile):
        if input_case.study.local_rules:
            if request.solver.single_objective is not None:
                raise ValueError("单微网经济目标仅适用于单微网优化")
            if request.scenario_type is not ScenarioType.SINGLE_MICROGRID:
                raise ValueError("单微网现行运行需要单微网任务")
            return runs.local(
                request,
                ((request.region, input_case),),
                input_case.revision,
                progress_callback,
                None,
            )
        result = runs.single_fleet(request, input_case, progress_callback, live_callback, trace)
        return project_storage_energy(
            result,
            (
                (
                    request.region,
                    input_case,
                    single_energy_history(result.single_execution),
                ),
            ),
        )
    if request.solver.single_objective is not None:
        raise ValueError("单微网经济目标需要多设备单微网输入")
    if isinstance(input_case, ClusterFleetProfile):
        if any(p.study.local_rules for _, p in input_case.profiles):
            if request.scenario_type is not ScenarioType.CLUSTER_COORDINATION:
                raise ValueError("集群现行运行需要集群任务")
            result = runs.local(
                request, input_case.profiles, input_case.revision, progress_callback, input_case
            )
        else:
            result = runs.cluster_fleet(
                request, input_case, progress_callback, live_callback, trace
            )
            energy_history = cluster_energy_history(result.cluster_execution)
            result = project_storage_energy(
                result,
                tuple(
                    (region, profile, energy_history.get(region, ()))
                    for region, profile in input_case.profiles
                ),
            )
        return with_uncomputed_tie_flows(result, input_case.tie_names)
    if request.scenario_type is ScenarioType.CLUSTER_COORDINATION and request.steps < 4:
        raise ValueError("cluster scenarios require at least four time steps for joint planning")
    if input_case is not None and input_case.dataset_revision == "research-cluster-v1":
        if request.scenario_type is not ScenarioType.CLUSTER_COORDINATION:
            raise ValueError("自组合集群只支持正常集群协调实验")
        if request.region not in {mg.name for mg in input_case.microgrids}:
            raise ValueError("关注区域不在组合集群中")
    if request.patent2_case is not None:
        if input_case is not None:
            raise ValueError("patent2 inputs are fixed by the recorded study scenario")
        return runs.patent_example(request, progress_callback, live_callback, trace)
    validate_scenario_events(
        request.scenario_type.value,
        request.region,
        request.events,
        available_regions=[mg.name for mg in input_case.microgrids]
        if input_case is not None
        else None,
    )
    if input_case is not None and len(input_case.time_hours) != request.steps:
        raise ValueError("explicit case length must match requested steps")
    if request.scenario_type is ScenarioType.SINGLE_MICROGRID:
        return runs.single_reference(
            request,
            progress_callback,
            input_case=input_case,
            live_callback=live_callback,
            trace=trace,
        )
    if request.scenario_type is ScenarioType.CLUSTER_COORDINATION:
        return runs.cluster_reference(
            request,
            progress_callback,
            input_case=input_case,
            live_callback=live_callback,
            trace=trace,
        )
    raise ValueError(f"unsupported scenario type: {request.scenario_type}")
