"""HTTP and WebSocket handlers for observed simulation jobs and recorded results."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Literal, Protocol, cast

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse
from pydantic import JsonValue
from starlette.requests import HTTPConnection

from oilfield_energy.modules.reporting.api import public_record
from oilfield_energy.modules.studies.contracts import Patent2RunRequest
from oilfield_energy.runtime.algorithm_trace import AlgorithmTraceBatch
from oilfield_energy.runtime.job_budget import JobQueueCapacityError
from oilfield_energy.runtime.retention import RetentionCapacityError
from oilfield_energy.workflows.simulation.contracts import (
    ScenarioType,
    SimulationRequest,
    SolverFormulation,
    SolverOptions,
)
from oilfield_energy.workflows.simulation.contracts_job import JobStatus, RunHistoryEntry
from oilfield_energy.workflows.simulation.contracts_result import SimulationResult

from .research_http import editor_response, local_editor


class SimulationJobs(Protocol):
    def create(self, request: SimulationRequest) -> JobStatus: ...
    def get(self, simulation_id: str) -> JobStatus: ...
    def cancel(self, simulation_id: str) -> JobStatus: ...
    def is_local_research(self, simulation_id: str) -> bool: ...
    def recent_single_results(self) -> list[JobStatus]: ...
    def recent_patent2_results(self) -> list[JobStatus]: ...
    def run_history(self, scenario: str) -> list[RunHistoryEntry]: ...
    def read_result(self, simulation_id: str) -> bytes: ...
    def live(self, simulation_id: str, after: int, stream: str | None) -> dict[str, JsonValue]: ...
    def algorithm_trace(
        self, simulation_id: str, after: int, stream: str | None
    ) -> dict[str, JsonValue]: ...


class ResultResearch(Protocol):
    def archived_result(self, job_id: str) -> SimulationResult | None: ...
    def verify_fleet_result(
        self,
        job_id: str,
        result: SimulationResult,
        selected_case: str | None,
        selected_revision: str | None,
    ) -> bool: ...
    def result_revision(self, job_id: str, recorded_digest: str | None) -> dict[str, str]: ...


class _JobPump(Protocol):
    @property
    def error(self) -> BaseException | None: ...


directory_router = APIRouter()
job_router = APIRouter()


def _jobs(connection: HTTPConnection) -> SimulationJobs:
    pump = cast(_JobPump, connection.app.state.job_pump)
    if pump.error is not None:
        raise HTTPException(status_code=503, detail="simulation queue is unavailable")
    return cast(SimulationJobs, connection.app.state.job_manager)


def _result_research(connection: HTTPConnection) -> ResultResearch:
    return cast(ResultResearch, connection.app.state.research_lab)


Jobs = Annotated[SimulationJobs, Depends(_jobs)]


@directory_router.post(
    "/api/simulations",
    response_model=JobStatus,
    status_code=202,
    responses={
        429: {"description": "等待队列达到配置上限，暂不受理新任务"},
        507: {"description": "任务存储已达容量上限或无法完整统计，暂不受理新任务"},
    },
)
def create_simulation(request: SimulationRequest, job_manager: Jobs) -> JobStatus:
    """创建独立进程仿真会话；同一时刻最多运行一个重型任务。"""
    try:
        return job_manager.create(request)
    except JobQueueCapacityError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except RetentionCapacityError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc


@directory_router.get("/api/simulations/history", response_model=list[RunHistoryEntry])
def run_history(
    scenario: Literal["single_microgrid", "cluster_coordination"],
    job_manager: Jobs,
    request: Request,
) -> list[RunHistoryEntry] | JSONResponse:
    rows = job_manager.run_history(scenario)
    if not local_editor(request):
        return [row for row in rows if not job_manager.is_local_research(row.simulation_id)]
    return editor_response(request, [row.model_dump(mode="json") for row in rows], True)


@directory_router.get("/api/simulations/recent-single", response_model=list[JobStatus])
def recent_single_results(request: Request, job_manager: Jobs) -> list[JobStatus] | JSONResponse:
    rows = job_manager.recent_single_results()
    if local_editor(request):
        return editor_response(request, [r.model_dump(mode="json") for r in rows], True)
    return [row for row in rows if not job_manager.is_local_research(row.simulation_id)]


@job_router.get("/api/patent2/runs", response_model=list[JobStatus])
def patent2_runs(job_manager: Jobs) -> list[JobStatus]:
    return job_manager.recent_patent2_results()


@job_router.post(
    "/api/patent2/runs",
    response_model=JobStatus,
    status_code=202,
    responses={
        429: {"description": "等待队列达到配置上限，暂不受理新任务"},
        507: {"description": "任务存储已达容量上限或无法完整统计，暂不受理新任务"},
    },
)
def create_patent2_run(body: Patent2RunRequest, job_manager: Jobs) -> JobStatus:
    request = SimulationRequest(
        name="专利二 · " + ("正常初始电量" if body.scenario == "normal" else "低电量恢复"),
        scenario_type=ScenarioType.CLUSTER_COORDINATION,
        steps=4,
        patent2_case=body.scenario,
        storage_enabled=True,
        admm_max_iterations=1000,
        solver=SolverOptions(time_limit_seconds=60, formulation=SolverFormulation.MISOCP),
    )
    try:
        return job_manager.create(request)
    except JobQueueCapacityError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except RetentionCapacityError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc


def _local_job(
    request: Request | WebSocket, job_manager: SimulationJobs, simulation_id: str
) -> bool:
    try:
        private = job_manager.is_local_research(simulation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="仿真任务不存在或已下线") from exc
    if private and not local_editor(request):
        raise HTTPException(status_code=404, detail="仿真任务不存在或已下线")
    return private


@job_router.get("/api/simulations/{simulation_id}", response_model=JobStatus)
def get_simulation(
    simulation_id: str, job_manager: Jobs, request: Request
) -> JobStatus | JSONResponse:
    try:
        private = _local_job(request, job_manager, simulation_id)
        status = job_manager.get(simulation_id)
        if private:
            return editor_response(request, status.model_dump(mode="json"), True)
        return status
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="仿真任务不存在或已按保留策略自动清理，请重新运行仿真",
        ) from exc


@job_router.post("/api/simulations/{simulation_id}/cancel", response_model=JobStatus)
def cancel_simulation(
    simulation_id: str, job_manager: Jobs, request: Request
) -> JobStatus | JSONResponse:
    try:
        private = _local_job(request, job_manager, simulation_id)
        status = job_manager.cancel(simulation_id)
        return editor_response(request, status.model_dump(mode="json"), True) if private else status
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="仿真任务不存在或已按保留策略自动清理，请重新运行仿真",
        ) from exc


@job_router.get("/api/simulations/{simulation_id}/result", response_model=SimulationResult)
def get_simulation_result(
    simulation_id: str,
    job_manager: Jobs,
    request: Request,
    lab: Annotated[ResultResearch | None, Depends(_result_research)] = None,
    case_id: Annotated[str | None, Query(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")] = None,
    case_revision: Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")] = None,
) -> SimulationResult | JSONResponse:
    try:
        private = _local_job(request, job_manager, simulation_id)
        archived = lab.archived_result(simulation_id) if private and lab else None
        result = archived or SimulationResult.model_validate_json(
            job_manager.read_result(simulation_id)
        )
        if result.metadata.scenario_type == "communication_fault":
            raise HTTPException(status_code=404, detail="仿真任务不存在或已下线")
        if (case_id is None) != (case_revision is None):
            raise HTTPException(status_code=422, detail="核对所选算例须同时提供算例 ID 和版本。")
        if lab is None and case_id is not None:
            raise RuntimeError("结果身份核对失败，任务缺少对应的冻结算例记录。")
        fleet = lab is not None and lab.verify_fleet_result(
            simulation_id, result, case_id, case_revision
        )
        if private:
            return editor_response(request, result.model_dump(mode="json"), True)
        if lab is not None and not fleet:
            revisions = lab.result_revision(simulation_id, result.metadata.dataset_sha256)
            if revisions:
                data = public_record(result.model_dump(mode="json"), digests=revisions)
                return SimulationResult.model_validate_json(json.dumps(data, ensure_ascii=False))
        return result
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="仿真任务不存在或已按保留策略自动清理，请重新运行仿真",
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail="结果不符合当前契约；历史单微电网结果请通过归档环境读取",
        ) from exc


@job_router.get("/api/simulations/{simulation_id}/live", response_model=dict)
def simulation_live(
    simulation_id: str,
    job_manager: Jobs,
    request: Request,
    after: int = Query(default=0, ge=0),
    stream: str | None = None,
) -> dict[str, JsonValue] | JSONResponse:
    """Read committed display events; this never advances the simulation."""
    try:
        private = _local_job(request, job_manager, simulation_id)
        batch = job_manager.live(simulation_id, after, stream)
        return editor_response(request, batch, True) if private else batch
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="仿真任务不存在") from exc


@job_router.get(
    "/api/simulations/{simulation_id}/algorithm-trace", response_model=AlgorithmTraceBatch
)
def simulation_algorithm_trace(
    simulation_id: str,
    job_manager: Jobs,
    request: Request,
    after: int = Query(default=0, ge=0),
    stream: str | None = None,
) -> AlgorithmTraceBatch | JSONResponse:
    """Return at most 128 committed observations. A changed stream resets the cursor."""
    try:
        private = _local_job(request, job_manager, simulation_id)
        batch = job_manager.algorithm_trace(simulation_id, after, stream)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="仿真任务不存在") from exc
    model = AlgorithmTraceBatch.model_validate(batch)
    return editor_response(request, model.model_dump(mode="json"), True) if private else model


@job_router.websocket("/api/simulations/{simulation_id}/stream")
async def stream_simulation_status(
    websocket: WebSocket, simulation_id: str, job_manager: Jobs
) -> None:
    """推送真实任务阶段；断线只结束订阅，不影响独立求解进程。"""
    try:
        _local_job(websocket, job_manager, simulation_id)
    except HTTPException:
        await websocket.close(code=4404)
        return
    await websocket.accept()
    try:
        while True:
            try:
                status = job_manager.get(simulation_id)
            except KeyError:
                await websocket.send_json(
                    {
                        "simulation_id": simulation_id,
                        "state": "failed",
                        "error_code": "NOT_FOUND",
                        "error_message": "仿真任务不存在或已按保留策略自动清理，请重新运行仿真",
                    }
                )
                await websocket.close(code=4404)
                return
            await websocket.send_json(status.model_dump(mode="json"))
            if status.state.value not in {"queued", "running"}:
                await websocket.close(code=1000)
                return
            await asyncio.sleep(0.25)
    except WebSocketDisconnect:
        return
