"""统一 FastAPI 网页入口，提供仿真任务和健康检查。"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import Annotated, Literal, cast

import cvxpy as cp
import uvicorn
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.requests import HTTPConnection

from .bootstrap.research_lab import CaseRunOptions, FrozenRun, ResearchLab, RunSpec, SingleInitialPreview
from .entrypoints.research_http import editor_response, local_editor, research_router
from .entrypoints.public_http import PublicRecordMiddleware
from .modules.reporting.api import public_record
from .bootstrap.adapters.patent2_example import describe_example
from .bootstrap.adapters.single_example import describe_single_example
from .bootstrap.field_initialization import (
    create_control_cycle_preparer,
    create_execution_services,
    create_field_initializer,
    create_pcc_target_requester,
    create_planning_updater,
    create_recovery_services,
    create_snapshot_submitter,
)
from .entrypoints.field_initialization_http import router as field_initialization_router
from .runtime.algorithm_trace import AlgorithmTraceBatch
from .job_manager import JobStatus, RunHistoryEntry, SimulationJobManager
from .runtime.job_budget import JobExecutionLimits, JobQueueCapacityError
from .runtime.worker_process import WorkerLauncher, launch_worker
from .modules.studies.contracts import Patent2Inputs, Patent2RunRequest, Patent2Scenario
from .runtime.periodic import PeriodicWorker
from .runtime.retention import RetentionCapacityError, RetentionPolicy
from .service import ScenarioType, SimulationRequest, SimulationResult, run_simulation
from .workflows.field_initialization.api import ExecutionTransport, RecoveryVerifier
from .workflows.single_execution.contracts_example import SingleExampleInputs


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    service: str
    schema_version: str
    solvers: list[str]
    packages: dict[str, str]


router = APIRouter()


def _jobs(connection: HTTPConnection) -> SimulationJobManager:
    pump = cast(PeriodicWorker, connection.app.state.job_pump)
    if pump.error is not None:
        raise HTTPException(status_code=503, detail="simulation queue is unavailable")
    return cast(SimulationJobManager, connection.app.state.job_manager)


def _research_lab(connection: HTTPConnection) -> ResearchLab:
    return cast(ResearchLab, connection.app.state.research_lab)


Jobs = Annotated[SimulationJobManager, Depends(_jobs)]


def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service="oilfield-energy-simulation",
        schema_version="1.0.0",
        solvers=sorted(cp.installed_solvers()),
        packages={
            package: metadata.version(package)
            for package in ("numpy", "scipy", "cvxpy", "pyscipopt", "fastapi")
        },
    )


@router.get(
    "/api/health", response_model=HealthResponse, operation_id="health_api_health_get"
)
def service_health(jobs: Jobs) -> HealthResponse:
    return health()


@router.post("/api/simulations/quick", response_model=SimulationResult)
def run_quick_simulation(request: SimulationRequest) -> SimulationResult:
    """同步运行一个快速单微网算例，用于首个真实端到端闭环。"""
    if request.scenario_type is not ScenarioType.SINGLE_MICROGRID or request.steps > 24:
        raise HTTPException(
            status_code=422,
            detail="quick simulation accepts single_microgrid with at most 24 quarter-hour intervals",
        )
    if request.single_boundary is not None or request.single_research is not None:
        raise HTTPException(
            status_code=422,
            detail="快速仿真使用内置多设备算例。自定义边界与扰动请通过研发算例配置。",
        )
    try:
        return run_simulation(request)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post(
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


@router.get("/api/simulations/history", response_model=list[RunHistoryEntry])
def run_history(
    scenario: Literal["single_microgrid", "cluster_coordination"], job_manager: Jobs, request: Request,
) -> list[RunHistoryEntry] | JSONResponse:
    rows = job_manager.run_history(scenario)
    if not local_editor(request):
        return [row for row in rows if not job_manager.is_local_research(row.simulation_id)]
    return editor_response(request, [row.model_dump(mode="json") for row in rows], True)


@router.get("/api/simulations/recent-single", response_model=list[JobStatus])
def recent_single_results(request: Request, job_manager: Jobs):
    rows = job_manager.recent_single_results()
    if local_editor(request):
        return editor_response(request, [r.model_dump(mode="json") for r in rows], True)
    return [row for row in rows if not job_manager.is_local_research(row.simulation_id)]


@router.get("/api/patent2/inputs", response_model=Patent2Inputs)
def patent2_inputs(scenario: Patent2Scenario = "normal") -> Patent2Inputs:
    return describe_example(scenario)


@router.get("/api/single-example/inputs", response_model=SingleExampleInputs)
def single_example_inputs() -> SingleExampleInputs:
    return describe_single_example()


@router.get("/api/patent2/runs", response_model=list[JobStatus])
def patent2_runs(job_manager: Jobs) -> list[JobStatus]:
    return job_manager.recent_patent2_results()


@router.post(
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
        name="专利二 · "
        + ("正常初始电量" if body.scenario == "normal" else "低电量恢复"),
        scenario_type="cluster_coordination",
        steps=4,
        patent2_case=body.scenario,
        storage_enabled=True,
        admm_max_iterations=1000,
        solver={"time_limit_seconds": 60, "formulation": "misocp"},
    )
    try:
        return job_manager.create(request)
    except JobQueueCapacityError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except RetentionCapacityError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc


def _local_job(request: Request | WebSocket, job_manager, simulation_id: str) -> bool:
    try:
        private = job_manager.is_local_research(simulation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="仿真任务不存在或已下线") from exc
    if private and not local_editor(request):
        raise HTTPException(status_code=404, detail="仿真任务不存在或已下线")
    return private


@router.get("/api/simulations/{simulation_id}", response_model=JobStatus)
def get_simulation(simulation_id: str, job_manager: Jobs, request: Request) -> JobStatus | JSONResponse:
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


@router.post("/api/simulations/{simulation_id}/cancel", response_model=JobStatus)
def cancel_simulation(simulation_id: str, job_manager: Jobs, request: Request):
    try:
        private = _local_job(request, job_manager, simulation_id)
        status = job_manager.cancel(simulation_id)
        return editor_response(request, status.model_dump(mode="json"), True) if private else status
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="仿真任务不存在或已按保留策略自动清理，请重新运行仿真",
        ) from exc


@router.get("/api/simulations/{simulation_id}/result", response_model=SimulationResult)
def get_simulation_result(
    simulation_id: str,
    job_manager: Jobs,
    request: Request,
    lab: Annotated[ResearchLab | None, Depends(_research_lab)] = None,
    case_id: Annotated[str | None, Query(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")] = None,
    case_revision: Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")] = None,
) -> SimulationResult:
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
        fleet = lab is not None and lab.verify_fleet_result(simulation_id, result, case_id, case_revision)
        if private:
            return editor_response(request, result.model_dump(mode="json"), True)
        if lab is not None and not fleet:
            revisions = lab.result_revision(
                simulation_id, result.metadata.dataset_sha256
            )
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


@router.get("/api/simulations/{simulation_id}/live")
def simulation_live(
    simulation_id: str,
    job_manager: Jobs,
    request: Request,
    after: int = Query(default=0, ge=0),
    stream: str | None = None,
) -> dict:
    """Read committed display events; this never advances the simulation."""
    try:
        private = _local_job(request, job_manager, simulation_id)
        batch = job_manager.live(simulation_id, after, stream)
        return editor_response(request, batch, True) if private else batch
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="仿真任务不存在") from exc


@router.get("/api/simulations/{simulation_id}/algorithm-trace")
def simulation_algorithm_trace(
    simulation_id: str,
    job_manager: Jobs,
    request: Request,
    after: int = Query(default=0, ge=0),
    stream: str | None = None,
) -> AlgorithmTraceBatch:
    """Return at most 128 committed observations. A changed stream resets the cursor."""
    try:
        private = _local_job(request, job_manager, simulation_id)
        batch = job_manager.algorithm_trace(simulation_id, after, stream)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="仿真任务不存在") from exc
    model = AlgorithmTraceBatch.model_validate(batch)
    return editor_response(request, model.model_dump(mode="json"), True) if private else model


@router.websocket("/api/simulations/{simulation_id}/stream")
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


def create_app(
    root: Path | None = None,
    *,
    retention: RetentionPolicy = RetentionPolicy(),
    execution_limits: JobExecutionLimits = JobExecutionLimits(),
    worker_launcher: WorkerLauncher = launch_worker,
    field_transport: ExecutionTransport | None = None,
    field_clock: Callable[[], datetime] | None = None,
    field_recovery_verifier: RecoveryVerifier | None = None,
) -> FastAPI:
    """Assemble the unified local API; all workers belong to its lifespan."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        manager = SimulationJobManager(
            root,
            retention=retention,
            execution_limits=execution_limits,
            worker_launcher=worker_launcher,
        )
        pump = PeriodicWorker(manager.tick, 0.1)
        application.state.job_manager = manager
        application.state.research_lab = ResearchLab(
            (root if root is not None else Path("artifacts")) / "research-versions", manager
        )
        application.state.job_pump = pump
        application.state.field_initializer = create_field_initializer(
            (root if root is not None else Path("artifacts"))
            / "field-initialization",
            transport=field_transport,
            clock=field_clock,
        )
        application.state.planning_updater = create_planning_updater(
            (root if root is not None else Path("artifacts"))
            / "field-initialization",
            clock=field_clock,
        )
        application.state.pcc_target_requester = create_pcc_target_requester(
            (root if root is not None else Path("artifacts"))
            / "field-initialization",
            clock=field_clock,
        )
        application.state.control_cycle_preparer = create_control_cycle_preparer(
            (root if root is not None else Path("artifacts"))
            / "field-initialization",
            transport=field_transport,
            clock=field_clock,
        )
        application.state.snapshot_submitter = create_snapshot_submitter(
            (root if root is not None else Path("artifacts"))
            / "field-initialization",
            clock=field_clock,
        )
        (
            application.state.execution_reporter,
            application.state.field_status_query,
            application.state.field_stopper,
            application.state.field_dispatcher,
        ) = create_execution_services(
            (root if root is not None else Path("artifacts"))
            / "field-initialization",
            transport=field_transport,
            clock=field_clock,
        )
        (application.state.recovery_preparer, application.state.run_resumer) = (
            create_recovery_services(
                (root if root is not None else Path("artifacts"))
                / "field-initialization",
                clock=field_clock,
                transport=field_transport,
                verifier=field_recovery_verifier,
            )
        )
        try:
            application.state.research_lab.publish_default_cases()
            pump.start()
            yield
        finally:
            try:
                pump.close()
            finally:
                manager.close()

    application = FastAPI(
        title="油田微电网新能源协同控制仿真服务",
        description="单机离线模拟数据服务；不连接真实 D5000、SCADA 或现场设备。",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.add_middleware(PublicRecordMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:3000", "http://localhost:3000"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["Content-Type"],
        expose_headers=["X-Content-SHA256", "Content-Disposition"],
    )
    application.include_router(router)
    application.include_router(research_router(
        _research_lab, RunSpec, CaseRunOptions, FrozenRun, JobStatus, SingleInitialPreview,
    ))
    application.include_router(field_initialization_router)
    return application


app = create_app()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the unified local simulation Web API"
    )
    parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
