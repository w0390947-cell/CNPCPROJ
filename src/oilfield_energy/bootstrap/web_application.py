"""Assemble the local FastAPI app and the resources it owns."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack, asynccontextmanager
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import cast

import cvxpy as cp
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.requests import HTTPConnection

from ..entrypoints.field_initialization_http import router as field_initialization_router
from ..entrypoints.public_http import PublicRecordMiddleware
from ..entrypoints.research_http import research_router
from ..entrypoints.simulation_public_http import HealthResponse, bind_public_simulation
from ..runtime.job_budget import JobExecutionLimits
from ..runtime.periodic import PeriodicWorker
from ..runtime.retention import RetentionPolicy
from ..runtime.worker_process import WorkerLauncher, launch_worker
from ..workflows.field_initialization.api import ExecutionTransport, RecoveryVerifier
from ..workflows.simulation.contracts_job import JobStatus
from .adapters.patent2_example import describe_example
from .adapters.simulation import run_simulation as run_simulation
from .adapters.simulation_jobs import SimulationJobManager
from .adapters.single_example import describe_single_example
from .field_initialization import (
    create_control_cycle_preparer,
    create_execution_services,
    create_field_initializer,
    create_pcc_target_requester,
    create_planning_updater,
    create_recovery_services,
    create_snapshot_submitter,
)
from .research_lab import (
    CaseRunOptions,
    FrozenRun,
    ResearchLab,
    RunSpec,
    SingleInitialPreview,
)


def _research_lab(connection: HTTPConnection) -> ResearchLab:
    return cast(ResearchLab, connection.app.state.research_lab)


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


_public_routes = bind_public_simulation(
    health_probe=health,
    simulate=run_simulation,
    patent2_probe=describe_example,
    single_probe=describe_single_example,
)
router = _public_routes.router
service_health = _public_routes.service_health
run_quick_simulation = _public_routes.run_quick_simulation
patent2_inputs = _public_routes.patent2_inputs
single_example_inputs = _public_routes.single_example_inputs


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
        with ExitStack() as lifecycle:
            manager = SimulationJobManager(
                root,
                retention=retention,
                execution_limits=execution_limits,
                worker_launcher=worker_launcher,
            )
            lifecycle.callback(manager.close)
            pump = PeriodicWorker(manager.tick, 0.1)
            lifecycle.callback(pump.close)
            state_root = root if root is not None else Path("artifacts")
            field_root = state_root / "field-initialization"
            application.state.job_manager = manager
            application.state.research_lab = ResearchLab(state_root / "research-versions", manager)
            application.state.job_pump = pump
            application.state.field_initializer = create_field_initializer(
                field_root,
                transport=field_transport,
                clock=field_clock,
            )
            application.state.planning_updater = create_planning_updater(
                field_root,
                clock=field_clock,
            )
            application.state.pcc_target_requester = create_pcc_target_requester(
                field_root,
                clock=field_clock,
            )
            application.state.control_cycle_preparer = create_control_cycle_preparer(
                field_root,
                transport=field_transport,
                clock=field_clock,
            )
            application.state.snapshot_submitter = create_snapshot_submitter(
                field_root,
                clock=field_clock,
            )
            (
                application.state.execution_reporter,
                application.state.field_status_query,
                application.state.field_stopper,
                application.state.field_dispatcher,
            ) = create_execution_services(
                field_root,
                transport=field_transport,
                clock=field_clock,
            )
            (application.state.recovery_preparer, application.state.run_resumer) = (
                create_recovery_services(
                    field_root,
                    clock=field_clock,
                    transport=field_transport,
                    verifier=field_recovery_verifier,
                )
            )
            application.state.research_lab.publish_default_cases()
            pump.start()
            yield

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
    application.include_router(
        research_router(
            _research_lab,
            RunSpec,
            CaseRunOptions,
            FrozenRun,
            JobStatus,
            SingleInitialPreview,
        )
    )
    application.include_router(field_initialization_router)
    return application


app = create_app()
