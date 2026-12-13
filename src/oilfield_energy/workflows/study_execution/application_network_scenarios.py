"""Assess fixed operating points in explicit base, fault and transfer stages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from oilfield_energy.modules.grid.api import assess_network_model
from oilfield_energy.modules.grid.contracts import NetworkModelV2, NetworkReadiness
from oilfield_energy.modules.power_flow.api import (
    evaluate_operating_point,
    operating_point_input_reasons,
)
from oilfield_energy.modules.power_flow.contracts import (
    NetworkOperatingPoint,
    NetworkSecurityLimits,
    PointFlowResult,
    PointInputValidation,
    ScenarioStatus,
)

from .contracts_network_scenarios import (
    NetworkScenario,
    NetworkScenarioBatch,
    NetworkScenarioResult,
    ScenarioStageResult,
)


def build_network_scenarios(
    model: NetworkModelV2,
    operating_mode_ids: Sequence[str] | None = None,
    *,
    recovery_modes: Mapping[tuple[str, str], str] | None = None,
) -> tuple[NetworkScenario, ...]:
    """每个所选运行方式的基态及全部已登记启用的N−1；转供必须显式映射。"""
    mode_ids = (
        tuple(operating_mode_ids)
        if operating_mode_ids is not None
        else tuple(mode.mode_id for mode in model.operating_modes)
    )
    if not mode_ids or len(set(mode_ids)) != len(mode_ids):
        raise ValueError("select at least one unique operating mode")
    recoveries = dict(recovery_modes or {})
    pairs = {
        (mode, c.contingency_id)
        for mode in mode_ids
        for c in model.contingencies
        if c.enabled and c.order == 1
    }
    if not set(recoveries).issubset(pairs):
        raise ValueError("recovery mapping references an unselected mode/contingency")
    scenarios: list[NetworkScenario] = []
    for mode in mode_ids:
        scenarios.append(NetworkScenario(f"mode:{mode}", mode))
        for contingency in model.contingencies:
            if contingency.enabled and contingency.order == 1:
                scenarios.append(
                    NetworkScenario(
                        f"mode:{mode}/outage:{contingency.contingency_id}",
                        mode,
                        contingency.contingency_id,
                        recoveries.get((mode, contingency.contingency_id)),
                    )
                )
    return tuple(scenarios)


def _stage(
    model: NetworkModelV2,
    mode_id: str,
    contingency_id: str | None,
    label: str,
    points: Sequence[NetworkOperatingPoint],
    limits: NetworkSecurityLimits,
    point_inputs: tuple[PointInputValidation, ...],
) -> ScenarioStageResult:
    readiness: NetworkReadiness = assess_network_model(
        model, mode_id, contingency_id=contingency_id
    )
    samples: tuple[PointFlowResult, ...] = ()
    reasons = readiness.blockers
    if not readiness.structurally_valid:
        status = ScenarioStatus.INVALID_INPUT
    elif readiness.disconnected_bus_ids:
        status = ScenarioStatus.ISLANDED
    elif not readiness.ready_for_current_solver:
        status = ScenarioStatus.UNSUPPORTED
    else:
        status = ScenarioStatus.SECURE
    topology_status = status
    if status is not ScenarioStatus.SECURE:
        # Preserve both topology and invalid-input evidence without running AC.
        samples = tuple(
            PointFlowResult(p.point_id, p.source, ScenarioStatus.INVALID_INPUT, p.reasons)
            for p in point_inputs
            if not p.valid
        )
        if samples:
            status = ScenarioStatus.INVALID_INPUT
    else:
        network = readiness.require_current_solver_ready()
        samples = tuple(evaluate_operating_point(network, p, limits) for p in points)
        status = ScenarioStatus.SECURE
        for candidate in (
            ScenarioStatus.INVALID_INPUT,
            ScenarioStatus.NOT_CONVERGED,
            ScenarioStatus.VIOLATION,
        ):
            if any(sample.status is candidate for sample in samples):
                status = candidate
                break
    return ScenarioStageResult(
        label,
        mode_id,
        contingency_id,
        status,
        reasons,
        readiness.active_branch_ids,
        readiness.reachable_bus_ids,
        readiness.disconnected_bus_ids,
        samples,
        topology_status,
    )


def evaluate_network_scenarios(
    model: NetworkModelV2,
    points: Sequence[NetworkOperatingPoint],
    scenarios: Sequence[NetworkScenario],
    limits: NetworkSecurityLimits,
) -> NetworkScenarioBatch:
    """逐场景固定注入静态校核；一个场景失败不会抹掉其他场景证据。"""
    points, scenarios = tuple(points), tuple(scenarios)
    if not points or not scenarios:
        raise ValueError("at least one operating point and scenario are required")
    if len({p.point_id for p in points}) != len(points):
        raise ValueError("operating point IDs must be unique")
    if len({s.scenario_id for s in scenarios}) != len(scenarios):
        raise ValueError("scenario IDs must be unique")
    point_inputs = tuple(
        PointInputValidation(
            point.point_id,
            point.source,
            operating_point_input_reasons(point, tuple(bus.bus_id for bus in model.buses)),
        )
        for point in points
    )
    contingencies = {item.contingency_id: item for item in model.contingencies}
    results: list[NetworkScenarioResult] = []
    for scenario in scenarios:
        contingency = (
            contingencies.get(scenario.contingency_id)
            if scenario.contingency_id is not None
            else None
        )
        outaged = contingency.outaged_branch_ids if contingency else ()
        base = assess_network_model(model, scenario.operating_mode_id)
        # 判定故障是否适用，依据故障前方式；转供方式不得把停运故障变成无操作。
        if (
            scenario.contingency_id is not None
            and contingency is not None
            and contingency.enabled
            and base.ready_for_current_solver
            and set(outaged).issubset({b.branch_id for b in model.branches})
            and not set(outaged).intersection(base.active_branch_ids)
        ):
            results.append(
                NetworkScenarioResult(
                    scenario,
                    outaged,
                    ScenarioStatus.NOT_APPLICABLE,
                    (),
                    ("OUTAGED_BRANCH_ALREADY_OFFLINE",),
                )
            )
            continue
        first = _stage(
            model,
            scenario.operating_mode_id,
            scenario.contingency_id,
            "post_fault" if scenario.contingency_id else "base",
            points,
            limits,
            point_inputs,
        )
        stages = [first]
        if (
            scenario.recovery_operating_mode_id is not None
            and first.status is not ScenarioStatus.INVALID_INPUT
        ):
            stages.append(
                _stage(
                    model,
                    scenario.recovery_operating_mode_id,
                    scenario.contingency_id,
                    "post_transfer",
                    points,
                    limits,
                    point_inputs,
                )
            )
        status = stages[-1].status
        if len(stages) == 2 and status is ScenarioStatus.SECURE:
            status = ScenarioStatus.TRANSFER_SECURE
        results.append(NetworkScenarioResult(scenario, outaged, status, tuple(stages)))
    # 对所有参与研究的故障前运行方式，列出未登记/未提交的在运单支路退出。
    uncovered: list[str] = []
    for mode_id in dict.fromkeys(s.operating_mode_id for s in scenarios):
        readiness = assess_network_model(model, mode_id)
        if not readiness.ready_for_current_solver:
            uncovered.append(f"{mode_id}:BASE_MODE_NOT_READY")
        if not any(s.operating_mode_id == mode_id and s.contingency_id is None for s in scenarios):
            uncovered.append(f"{mode_id}:BASE_CASE_NOT_REQUESTED")
        covered = {
            r.outaged_branch_ids[0]
            for r in results
            if r.scenario.operating_mode_id == mode_id
            and len(r.outaged_branch_ids) == 1
            and r.status not in (ScenarioStatus.INVALID_INPUT, ScenarioStatus.NOT_APPLICABLE)
        }
        uncovered.extend(
            f"{mode_id}:{branch}" for branch in readiness.active_branch_ids if branch not in covered
        )
    return NetworkScenarioBatch(
        model.network_id,
        model.provenance.source,
        model.provenance.dataset_version,
        model.provenance.synthetic,
        limits,
        tuple(results),
        tuple(uncovered),
        point_inputs,
    )
