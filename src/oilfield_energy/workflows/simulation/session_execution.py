"""Run and publish one admitted simulation attempt through explicit ports."""

import json
from collections.abc import Callable
from typing import Literal, Protocol, cast

from pydantic import JsonValue

from ...kernel.observability import ExecutionObserver
from ..research_case.contracts_hour import HourStudyResult
from .application_job_status import progress_status
from .contracts import (
    ProgressUpdate,
    ResearchSimulationRequest,
    ScenarioType,
    SimulationRequest,
    SimulationStage,
)
from .contracts_job import JobState, JobStatus
from .contracts_result import ResearchRunIdentity, SimulationResult
from .prepared_fleet import SimulationInput

SessionTraceNode = Literal["inputs", "reference", "execution", "publish"]


class SessionTrace(ExecutionObserver, Protocol):
    def stage(self, node: SessionTraceNode) -> None: ...
    def finish_stage(self, outcome: Literal["returned", "error"] = "returned") -> None: ...


class SessionRecords(Protocol):
    def read_status(self) -> JobStatus: ...
    def read_request(self) -> bytes: ...
    def write_status(self, status: JobStatus) -> None: ...
    def start_display(self) -> Callable[[dict[str, JsonValue]], None]: ...
    def start_trace(self) -> SessionTrace | None: ...
    def write_result(self, payload: object) -> None: ...
    def write_failure(self, error: Exception) -> None: ...


class SimulationRunner(Protocol):
    def __call__(
        self,
        request: ResearchSimulationRequest,
        progress: Callable[[ProgressUpdate], None],
        /,
        *,
        input_case: SimulationInput | None = None,
        live_callback: Callable[[dict[str, JsonValue]], None],
        trace: ExecutionObserver | None,
    ) -> SimulationResult: ...


_STAGE_NODES: dict[SimulationStage, SessionTraceNode] = {
    SimulationStage.PREPARING_CASE: "inputs",
    SimulationStage.SOLVING_OPTIMIZED: "reference",
    SimulationStage.VALIDATING: "execution",
    SimulationStage.SERIALIZING: "publish",
    SimulationStage.SUCCEEDED: "publish",
}


def execute_session(
    records: SessionRecords,
    simulate: SimulationRunner,
    *,
    now: Callable[[], str],
    load_research_case: Callable[[dict[str, object]], SimulationInput] | None = None,
    load_prepared_case: Callable[[object], SimulationInput] | None = None,
    run_hour_case: Callable[[dict[str, object]], HourStudyResult] | None = None,
) -> None:
    status = records.read_status()
    trace: SessionTrace | None = None
    offline_study = False
    try:
        raw = records.read_request()
        envelope = cast(dict[str, object], json.loads(raw))
        case = None
        is_hourly = status.result_kind == "hourly_dispatch"
        if is_hourly:
            if run_hour_case is None or envelope.get("research_version") != 2:
                raise ValueError("小时调度任务需要受支持的工作进程和冻结输入")
            request = ResearchSimulationRequest.model_validate(envelope["request"])
        elif "research_version" in envelope:
            if load_research_case is None:
                raise ValueError("research jobs require the configured simulation worker")
            case = load_research_case(envelope)
            request = ResearchSimulationRequest.model_validate(envelope["request"])
        elif "offline_case" in envelope:
            offline_study = True
            if envelope["offline_case"] is not None:
                if load_prepared_case is None:
                    raise ValueError("prepared study jobs require the configured simulation worker")
                case = load_prepared_case(envelope["offline_case"])
            request = SimulationRequest.model_validate(envelope["request"])
        else:
            request = SimulationRequest.model_validate_json(raw)

        if not is_hourly and request.scenario_type in (
            ScenarioType.SINGLE_MICROGRID,
            ScenarioType.CLUSTER_COORDINATION,
        ):
            trace = records.start_trace()

        def report(update: ProgressUpdate) -> None:
            nonlocal status
            status = progress_status(status, update, updated_at=now())
            records.write_status(status)
            if trace is not None:
                trace.stage(_STAGE_NODES[update.stage])

        publish_event = records.start_display()

        def publish(event: dict[str, JsonValue]) -> None:
            publish_event(event)
            if trace is not None and event.get("kind") in ("cycle", "cluster_cycle"):
                trace.handoff(
                    "devices", "feedback", "cycle_feedback", minute=cast(int, event["minute"])
                )

        local_operation = None
        result: HourStudyResult | SimulationResult
        if is_hourly and run_hour_case is not None:
            report(
                ProgressUpdate(
                    stage=SimulationStage.SOLVING_OPTIMIZED,
                    label="计算四个时段的潮流及多储能调度",
                    sequence=1,
                    total_stages=2,
                )
            )
            result = run_hour_case(envelope)
        else:
            if case is None:
                result = simulate(request, report, live_callback=publish, trace=trace)
            else:
                result = simulate(
                    request, report, live_callback=publish, trace=trace, input_case=case
                )
            local_operation = result.local_operation
            if envelope.get("research_version") in (3, 4):
                identity = ResearchRunIdentity(
                    simulation_id=status.simulation_id,
                    case_id=cast(str, envelope["case_id"]),
                    case_revision=cast(str, envelope["revision"]),
                )
                result = result.model_copy(
                    update={
                        "metadata": result.metadata.model_copy(update={"research_run": identity}),
                    }
                )
        if trace is not None:
            trace.handoff("execution", "publish", "committed_evidence")
        records.write_result(result.model_dump(mode="json"))
        if trace is not None:
            trace.finish_stage()
        incomplete = bool(local_operation and local_operation.failure)
        stage_label = "仿真与校核完成"
        if local_operation is not None:
            stage_label = "仿真未完成，已保存部分运行记录" if incomplete else "仿真已完成"
        status = status.model_copy(
            update={
                "state": JobState.SUCCEEDED,
                "updated_at": now(),
                "stage": "succeeded",
                "stage_label": stage_label,
                "stage_sequence": status.total_stages,
                "result_available": True,
                "local_operation_incomplete": True if incomplete else None,
                "error_code": None,
                "error_message": None,
            }
        )
        records.write_status(status)
    except Exception as exc:
        if trace is not None:
            trace.finish_stage("error")
        records.write_failure(exc)
        records.write_status(
            status.model_copy(
                update={
                    "state": JobState.FAILED,
                    "updated_at": now(),
                    "stage": "failed",
                    "stage_label": "仿真失败",
                    "result_available": False,
                    "error_code": "INVALID_STUDY_INPUT"
                    if offline_study and isinstance(exc, ValueError)
                    else "SIMULATION_FAILED",
                    "error_message": str(exc),
                }
            )
        )
        raise
