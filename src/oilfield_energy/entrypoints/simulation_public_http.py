"""HTTP transport for capability checks, quick simulations and example inputs."""

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

from ..modules.studies.contracts import Patent2Inputs, Patent2Scenario
from ..workflows.simulation.contracts import ScenarioType, SimulationRequest
from ..workflows.simulation.contracts_result import SimulationResult
from ..workflows.single_execution.contracts_example import SingleExampleInputs
from .simulation_http import Jobs, directory_router, job_router


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    service: str
    schema_version: str
    solvers: list[str]
    packages: dict[str, str]


@dataclass(frozen=True)
class PublicSimulationRoutes:
    router: APIRouter
    service_health: Callable[[Jobs], HealthResponse]
    run_quick_simulation: Callable[[SimulationRequest], SimulationResult]
    patent2_inputs: Callable[..., Patent2Inputs]
    single_example_inputs: Callable[[], SingleExampleInputs]


def bind_public_simulation(
    *,
    health_probe: Callable[[], HealthResponse],
    simulate: Callable[[SimulationRequest], SimulationResult],
    patent2_probe: Callable[[Patent2Scenario], Patent2Inputs],
    single_probe: Callable[[], SingleExampleInputs],
) -> PublicSimulationRoutes:
    router = APIRouter()

    @router.get("/api/health", response_model=HealthResponse, operation_id="health_api_health_get")
    def service_health(jobs: Jobs) -> HealthResponse:
        return health_probe()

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
            return simulate(request)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    # Keep the public router's route list and registration order available to existing callers.
    router.routes.extend(directory_router.routes)

    @router.get("/api/patent2/inputs", response_model=Patent2Inputs)
    def patent2_inputs(scenario: Patent2Scenario = "normal") -> Patent2Inputs:
        return patent2_probe(scenario)

    @router.get("/api/single-example/inputs", response_model=SingleExampleInputs)
    def single_example_inputs() -> SingleExampleInputs:
        return single_probe()

    router.routes.extend(job_router.routes)

    return PublicSimulationRoutes(
        router, service_health, run_quick_simulation, patent2_inputs, single_example_inputs
    )
