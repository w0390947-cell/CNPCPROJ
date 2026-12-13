"""Bind simulation modes to their installed numerical and input adapters."""

from __future__ import annotations

from ...kernel.observability import ExecutionObserver
from ...workflows.simulation.application_run import (
    LiveCallback,
    SimulationRuns,
    run_prepared_simulation,
)
from ...workflows.simulation.contracts import (
    ProgressUpdate,
    ResearchSimulationRequest,
    SimulationStage,
)
from ...workflows.simulation.contracts_result import SimulationResult
from ...workflows.simulation.prepared_fleet import SimulationInput
from ...workflows.simulation.progress import ProgressCallback
from ...workflows.simulation.progress import emit_progress as _emit
from .patent2_example import build_example, describe_example, finish_example, source_digest
from .simulation_fleet import run_cluster_fleet_simulation, run_single_fleet_simulation
from .simulation_local import run_local_simulation
from .simulation_reference import (
    preview_single_initial as preview_single_initial,
)
from .simulation_reference import (
    run_cluster_reference_simulation,
    run_single_reference_simulation,
)
from .single_execution import packaged_single_profile


def _run_patent_example(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None,
    live_callback: LiveCallback | None,
    trace: ExecutionObserver | None,
) -> SimulationResult:
    assert request.patent2_case is not None
    input_case = build_example(request.patent2_case)
    inputs = describe_example(request.patent2_case, input_case)
    if live_callback is not None:
        live_callback({"kind": "cluster_study", "inputs": inputs.model_dump(mode="json")})
    digest = source_digest()

    def example_progress(update: ProgressUpdate) -> None:
        if progress_callback is not None:
            progress_callback(
                update.model_copy(
                    update={
                        "stage": SimulationStage.VALIDATING,
                        "label": "正在重放序列化执行证据（完整安全链复验，可能需要数分钟）",
                    }
                )
                if update.stage is SimulationStage.SUCCEEDED
                else update
            )

    result = run_cluster_reference_simulation(
        request, example_progress, input_case=input_case, live_callback=live_callback, trace=trace
    )
    evidence = finish_example(inputs, result.cluster_execution, code_sha256=digest)
    _emit(progress_callback, SimulationStage.SUCCEEDED, "实施例计算与证据整理完成", 5)
    return result.model_copy(update={"patent2_evidence": evidence})


def run_simulation(
    request: ResearchSimulationRequest,
    progress_callback: ProgressCallback | None = None,
    *,
    input_case: SimulationInput | None = None,
    live_callback: LiveCallback | None = None,
    trace: ExecutionObserver | None = None,
) -> SimulationResult:
    """按场景运行优化与协调流程，并返回统一网页契约。"""
    return run_prepared_simulation(
        request,
        progress_callback,
        input_case=input_case,
        live_callback=live_callback,
        trace=trace,
        runs=SimulationRuns(
            packaged_single=packaged_single_profile,
            local=run_local_simulation,
            single_fleet=run_single_fleet_simulation,
            cluster_fleet=run_cluster_fleet_simulation,
            single_reference=run_single_reference_simulation,
            cluster_reference=run_cluster_reference_simulation,
            patent_example=_run_patent_example,
        ),
    )
