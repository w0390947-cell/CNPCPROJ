"""Run and project local operating rules on frozen fleet inputs."""

from collections.abc import Callable

from ...modules.power_flow.contracts import (
    DailyPowerFactorAssessment,
    ExecutionNetworkAssessment,
    RadialEnvelope,
)
from ...modules.studies.contracts import DisturbanceSettings, ScenarioEvent, SecondInputPolicy
from ..research_case.contracts import OperatingEvidence
from .contracts import ResearchSimulationRequest, SimulationRequestRecord, SimulationStage
from .contracts_result import (
    ExecutiveSummary,
    SimulationMetadata,
    SimulationResult,
    TopologyEdge,
    TopologyNode,
)
from .prepared_fleet import ClusterFleetProfile, FleetNetworkIdentity, FleetProfile
from .progress import ProgressCallback, emit_progress
from .result_evidence import local_execution_bill
from .result_fleet_projection import project_storage_energy

LocalOperationOutcome = tuple[
    OperatingEvidence,
    dict[str, tuple[RadialEnvelope, FleetNetworkIdentity]],
    DailyPowerFactorAssessment | None,
    ExecutionNetworkAssessment | None,
]
SimulateLocalOperation = Callable[
    [
        tuple[tuple[str, FleetProfile], ...],
        SecondInputPolicy,
        list[ScenarioEvent],
        float,
        float,
        Callable[[int], None],
    ],
    LocalOperationOutcome,
]


def run_local_rules(
    request: ResearchSimulationRequest,
    profiles: tuple[tuple[str, FleetProfile], ...],
    revision: str,
    progress: ProgressCallback | None,
    cluster: ClusterFleetProfile | None = None,
    *,
    simulate: SimulateLocalOperation,
    timestamp: Callable[[], str],
) -> SimulationResult:
    first = profiles[0][1].study
    if any((p.study.start, p.study.periods) != (first.start, request.steps) for _, p in profiles):
        raise ValueError("现行运行成员的起点与时段必须对齐")
    settings = request.disturbance or (
        DisturbanceSettings()
        if cluster or first.safe_start
        else DisturbanceSettings(load_fraction=0, renewable_fraction=0)
    )
    sampling = SecondInputPolicy(
        step_seconds=request.sample_step_seconds,
        seed=settings.seed,
        correlation_seconds=settings.correlation_seconds,
        load_fraction=settings.load_fraction,
        renewable_fraction=settings.renewable_fraction,
    )
    emit_progress(progress, SimulationStage.PREPARING_CASE, "装配现行运行规则与网络", 1)
    evidence, networks, daily_pf, safety = simulate(
        profiles,
        sampling,
        request.events,
        cluster.import_limit_mw if cluster else first.pcc_max_mw,
        cluster.min_power_factor if cluster else first.min_power_factor,
        lambda minute: emit_progress(
            progress, SimulationStage.VALIDATING, f"现行规则与交流潮流已计算 {minute} 分钟", 3
        ),
    )
    rows = [row for region in evidence.regions.values() for row in region]
    headline = "现行运行未完成" if evidence.failure else "现行运行已完成"
    if evidence.joint_violation_minutes or any(row.violations for row in rows):
        headline += "，存在越限"
    nodes: list[TopologyNode] = []
    edges: list[TopologyEdge] = []
    for name, profile in profiles:
        network, identity = networks[name]
        labels = {node.id: node.name for node in profile.region.nodes}
        prefix = name + "/" if cluster else ""
        nodes.extend(
            TopologyNode(
                id=prefix + bus,
                label=labels[bus],
                kind="pcc" if i == network.slack else "main",
                region=name,
            )
            for i, bus in enumerate(network.buses)
        )
        edges.extend(
            TopologyEdge(
                id=prefix + key,
                source=prefix + network.buses[line.parent],
                target=prefix + network.buses[line.child],
                resistance_pu=line.r_pu,
                reactance_pu=line.x_pu,
                capacity_mva=line.rating_mva,
                tap_ratio=line.tap,
                branch_kind="transformer" if kind == "transformer" else "line",
                region=name,
            )
            for key, kind, line in zip(
                identity.branch_ids, identity.branch_kinds, network.branches, strict=True
            )
        )
    result = SimulationResult(
        metadata=SimulationMetadata(
            generated_at=timestamp(),
            scenario_type=request.scenario_type,
            region=request.region,
            steps=request.steps,
            dt_hours=first.step_minutes / 60,
            formulation="local_operating_rules",
            dataset_sha256=revision,
            profile_kind="local-pv-v1",
        ),
        request=SimulationRequestRecord.model_validate(request.model_dump()),
        local_operation=evidence,
        daily_power_factor=daily_pf,
        execution_network=safety if cluster is None else None,
        execution_bill=local_execution_bill(
            evidence, profiles[0][1].billing_inputs(sampling, request.events)
        )
        if cluster is None
        else None,
        executive_summary=ExecutiveSummary(
            overall_passed=False,
            assessment_status="not_applicable",
            headline=headline,
            optimized_economic_cost_cny=None,
            optimized_peak_import_mw=None,
            total_active_loss_mwh=None if evidence.failure else sum(row.loss_mwh for row in rows),
            minimum_power_factor=evidence.minimum_pf,
            minimum_voltage_pu=min((r.min_voltage_pu for r in rows), default=None),
            maximum_voltage_pu=max((r.max_voltage_pu for r in rows), default=None),
        ),
        validation_items=[],
        timeseries=[],
        topology_nodes=nodes,
        topology_edges=edges,
        comparison={},
        solver={},
    )
    return project_storage_energy(
        result,
        tuple(
            (name, p, tuple(r.storage_mwh for r in evidence.regions[name])) for name, p in profiles
        ),
    )
