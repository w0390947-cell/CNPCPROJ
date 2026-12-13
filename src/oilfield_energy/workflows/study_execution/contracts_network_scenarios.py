"""Requests and evidence for static network operating mode and contingency studies."""

from dataclasses import dataclass

from oilfield_energy.modules.power_flow.contracts import (
    NetworkSecurityLimits,
    PointFlowResult,
    PointInputValidation,
    ScenarioStatus,
)


@dataclass(frozen=True)
class NetworkScenario:
    scenario_id: str
    operating_mode_id: str
    contingency_id: str | None = None
    recovery_operating_mode_id: str | None = None

    def __post_init__(self) -> None:
        if not self.scenario_id.strip() or not self.operating_mode_id.strip():
            raise ValueError("scenario and operating mode IDs are required")
        if self.recovery_operating_mode_id is not None and self.contingency_id is None:
            raise ValueError("a recovery mode requires an explicit contingency")


@dataclass(frozen=True)
class ScenarioStageResult:
    stage: str
    operating_mode_id: str
    contingency_id: str | None
    status: ScenarioStatus
    reasons: tuple[str, ...]
    active_branch_ids: tuple[str, ...]
    reachable_bus_ids: tuple[str, ...]
    disconnected_bus_ids: tuple[str, ...]
    points: tuple[PointFlowResult, ...] = ()
    topology_status: ScenarioStatus | None = None


@dataclass(frozen=True)
class NetworkScenarioResult:
    scenario: NetworkScenario
    outaged_branch_ids: tuple[str, ...]
    status: ScenarioStatus
    stages: tuple[ScenarioStageResult, ...]
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class NetworkScenarioBatch:
    network_id: str
    data_source: str
    dataset_version: str
    synthetic: bool
    limits: NetworkSecurityLimits
    results: tuple[NetworkScenarioResult, ...]
    uncovered_n_minus_one: tuple[str, ...]
    point_inputs: tuple[PointInputValidation, ...] = ()

    @property
    def inputs_valid(self) -> bool | None:
        # Historical batches have no independent input-validation evidence.
        return all(point.valid for point in self.point_inputs) if self.point_inputs else None

    @property
    def all_final_states_secure(self) -> bool:
        applicable = [r for r in self.results if r.status is not ScenarioStatus.NOT_APPLICABLE]
        return bool(applicable) and all(
            r.status in (ScenarioStatus.SECURE, ScenarioStatus.TRANSFER_SECURE) for r in applicable
        )

    @property
    def all_immediate_states_secure(self) -> bool:
        applicable = [r for r in self.results if r.status is not ScenarioStatus.NOT_APPLICABLE]
        return bool(applicable) and all(
            bool(r.stages) and r.stages[0].status is ScenarioStatus.SECURE for r in applicable
        )

    @property
    def n_minus_one_coverage_complete(self) -> bool:
        # 完整覆盖与校核通过是两个不同概念。无故障场景时绝不报告覆盖完成。
        return (
            self.inputs_valid is True
            and not self.uncovered_n_minus_one
            and any(
                len(r.outaged_branch_ids) == 1 and r.status is not ScenarioStatus.NOT_APPLICABLE
                for r in self.results
            )
        )
