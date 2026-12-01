"""独立仿真工作进程入口。"""

from __future__ import annotations

import argparse
import json
import logging
import traceback
from pathlib import Path

from .runtime.algorithm_trace import AlgorithmTrace, TraceNode
from .job_manager import (
    JobState,
    JobStatus,
    atomic_write_json,
    progress_status,
    utc_now,
    write_job_status,
)
from .runtime.worker_lifetime import watch_owner_pipe
from .service import (
    ProgressUpdate, ResearchRunIdentity, ResearchSimulationRequest, ScenarioType, SimulationRequest,
    SimulationStage, run_simulation,
)
from .live_journal import LiveJournal

logger = logging.getLogger(__name__)
_STAGE_NODES: dict[SimulationStage, TraceNode] = {
    SimulationStage.PREPARING_CASE: "inputs",
    SimulationStage.SOLVING_OPTIMIZED: "reference",
    SimulationStage.VALIDATING: "execution",
    SimulationStage.SERIALIZING: "publish",
    SimulationStage.SUCCEEDED: "publish",
}


def run_session(
    session_dir: Path, *, managed: bool = False, load_research_case=None, run_hour_case=None
) -> None:
    if managed:
        watch_owner_pipe()
    status_path = session_dir / "status.json"
    request_path = session_dir / "request.json"
    status = JobStatus.model_validate_json(status_path.read_text(encoding="utf-8"))
    trace = None
    try:
        raw = request_path.read_bytes()
        envelope = json.loads(raw)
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
        else:
            request = SimulationRequest.model_validate_json(raw)

        if not is_hourly and request.scenario_type in (ScenarioType.SINGLE_MICROGRID, ScenarioType.CLUSTER_COORDINATION):
            try:
                trace = AlgorithmTrace(LiveJournal(session_dir, channel="algorithm").publish)
            except OSError:
                logger.warning("Algorithm observation journal could not start", exc_info=True)

        def report(update: ProgressUpdate) -> None:
            nonlocal status
            status = progress_status(status, update)
            write_job_status(session_dir, status)
            if trace is not None:
                trace.stage(_STAGE_NODES[update.stage])

        journal = LiveJournal(session_dir)

        def publish(event) -> None:
            journal.publish(event)
            if trace is not None and event.get("kind") in ("cycle", "cluster_cycle"):
                trace.handoff("devices", "feedback", "cycle_feedback", minute=event["minute"])

        local_operation = None
        if is_hourly:
            report(ProgressUpdate(
                stage=SimulationStage.SOLVING_OPTIMIZED, label="计算四个时段的潮流及多储能调度",
                sequence=1, total_stages=2,
            ))
            result = run_hour_case(envelope)
        else:
            result = run_simulation(
                request, report, live_callback=publish, trace=trace,
                **({"input_case": case} if case is not None else {}),
            )
            local_operation = result.local_operation
            if envelope.get("research_version") in (3, 4):
                identity = ResearchRunIdentity(
                    simulation_id=status.simulation_id,
                    case_id=envelope["case_id"],
                    case_revision=envelope["revision"],
                )
                result = result.model_copy(update={
                    "metadata": result.metadata.model_copy(update={"research_run": identity}),
                })
        if trace is not None:
            trace.handoff("execution", "publish", "committed_evidence")
        atomic_write_json(session_dir / "result.json", result.model_dump(mode="json"))
        if trace is not None:
            trace.finish_stage()
        incomplete = bool(local_operation and local_operation.failure)
        stage_label = "仿真与校核完成"
        if local_operation is not None:
            stage_label = "仿真未完成，已保存部分运行记录" if incomplete else "仿真已完成"
        status = status.model_copy(update={
            "state": JobState.SUCCEEDED,
            "updated_at": utc_now(),
            "stage": "succeeded",
            "stage_label": stage_label,
            "stage_sequence": status.total_stages,
            "result_available": True,
            "local_operation_incomplete": True if incomplete else None,
            "error_code": None,
            "error_message": None,
        })
        write_job_status(session_dir, status)
    except Exception as exc:
        if trace is not None:
            trace.finish_stage("error")
        (session_dir / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        write_job_status(session_dir, status.model_copy(update={
            "state": JobState.FAILED,
            "updated_at": utc_now(),
            "stage": "failed",
            "stage_label": "仿真失败",
            "result_available": False,
            "error_code": "SIMULATION_FAILED",
            "error_message": str(exc),
        }))
        raise


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--managed", action="store_true")
    args = parser.parse_args()
    run_session(args.session.resolve(), managed=args.managed)


if __name__ == "__main__":
    main()
