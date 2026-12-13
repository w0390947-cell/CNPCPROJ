"""Compare objective settings on two 15-minute Yan'an plans from one saved safety proof."""

import argparse
import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from time import monotonic

from oilfield_energy.bootstrap.adapters.cluster_fleet import coordinate_fleet_window
from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import (
    ClusterFleetProfile,
    PreparedClusterStart,
    prepare_cluster_start,
)
from oilfield_energy.bootstrap.adapters.research_catalog import ResearchCatalog, freeze_network
from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.simulation_input import load_simulation_input
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import (
    ClusterIntervalObjective,
    UncertifiedIntervalPlan,
)
from oilfield_energy.modules.dispatch.scip import (
    solve_cluster_intervals,
    solve_distributed_cluster_intervals,
)
from oilfield_energy.modules.power_flow.api import DailyLineMeter, DailyPowerFactorLine
from oilfield_energy.modules.resources.api import midpoint_state
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    bind_cluster_domain,
    cluster_continuation_box_at,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterSafetyEvidence,
    RegionalExecution,
)
from oilfield_energy.workflows.research_case.contracts_cluster_fleet import FrozenClusterFleetRun
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.install_yanan_cluster_objective import CALIBRATED_INPUT

STARTUP_SOLVER_SECONDS = 15.0
# Terminal identifiers mapped from the calibrated case inventory and its mode diagrams.
_EXTRA_TIE_METERS = {
    "HUAZIPING": (DailyPowerFactorLine(branch_id="huaziping-branch-2", label="313 化坪线", station_bus="hz_35_i"),),
    "XINZHAI": (
        DailyPowerFactorLine(branch_id="L06", label="313 王姚线", station_bus="wt_35"),
        DailyPowerFactorLine(branch_id="L07", label="312 姚武线", station_bus="wy_35"),
    ),
}
_TIE_METER_IDS = {
    "35 kV 化坪线": ("huaziping-branch-2", "pingqiao-branch-2"),
    "35 kV 王姚线（姚山 312／王台 313）": (None, "L06"),
    "35 kV 姚武线（姚山 314／武阳 312）": (None, "L07"),
}


def yanan_line_meter_points(
    region: str, declared_lines: tuple[DailyPowerFactorLine, ...]
) -> tuple[DailyPowerFactorLine, ...]:
    """Return the calibrated station terminals available for regional metering."""
    return declared_lines + _EXTRA_TIE_METERS.get(region, ())


def prepare_yanan_objective_case(
    catalog_dir: Path, sampling: SecondInputPolicy,
) -> tuple[FrozenClusterFleetRun, ClusterFleetProfile, PreparedClusterStart]:
    """Load the calibrated case and assemble the synchronized offline inputs."""
    catalog = ResearchCatalog(catalog_dir)
    entry = next(row for row in catalog.network_entries() if row.title == "延安区域微电网集群")
    case = catalog.network_revision(entry.case_id, CALIBRATED_INPUT)
    if case is None or freeze_network(case)[0] != CALIBRATED_INPUT:
        raise ValueError("缺少用于默认档复算的冻结算例")
    runtime = research_runtime()
    frozen = FrozenClusterFleetRun(
        case_id=entry.case_id, revision=CALIBRATED_INPUT, case=case, member_inputs=(), request={},
        code_sha256=source_digest(), runtime_versions=runtime,
    )
    inputs = load_simulation_input(frozen.model_dump(mode="json"))
    assert isinstance(inputs, ClusterFleetProfile)
    prepared = prepare_cluster_start(
        inputs.profiles, import_limit_mw=inputs.import_limit_mw, min_power_factor=inputs.min_power_factor,
        storage_enabled=True, solver_seconds=STARTUP_SOLVER_SECONDS, external_policy=sampling,
        startup_generation_fraction=inputs.startup_generation_fraction, backup_mode=inputs.backup_mode,
        network_objective=inputs.network_objective,
    )
    return frozen, inputs, prepared


def measure(
    catalog_dir: Path, proof_file: Path, seconds: float, *,
    execute_minutes: bool = False, distributed: bool = False, voltage_budget: float | None = None,
    audit_lines: bool = False, shaji_incomer_floor_mw: float | None = None,
    replay_finite_box: bool = False,
) -> dict[str, object]:
    if audit_lines and not execute_minutes:
        raise ValueError("线路计量需要执行短窗。")
    experiment_hash = sha256(Path(__file__).read_bytes()).hexdigest()
    sampling = SecondInputPolicy()
    frozen, inputs, prepared = prepare_yanan_objective_case(catalog_dir, sampling)
    case = frozen.case
    configured_domain = prepared.domain
    if replay_finite_box:
        configured_domain = configured_domain.model_copy(update={
            "policy": configured_domain.policy.model_copy(update={"finite_affine_ac": False}),
        })
    domain = bind_cluster_domain(configured_domain)
    raw = proof_file.read_bytes()
    saved = ClusterSafetyEvidence.model_validate_json(raw)
    proof = saved.initial_continuation
    if proof is None or proof.context_id != domain.context_id or proof.valid_until_minute != 1440:
        raise ValueError("后备证据的物理上下文或全天时间轴与当前模型不一致")
    choices = (
        ClusterIntervalObjective("cost"), ClusterIntervalObjective("voltage"), ClusterIntervalObjective("loss"),
        *(ClusterIntervalObjective("loss", budget) for budget in (0.0125, 0.015, 0.018, 0.0215)),
    ) if voltage_budget is None else (
        ClusterIntervalObjective("cost"), ClusterIntervalObjective("loss", voltage_budget),
    )
    executed_budget = 0.015 if voltage_budget is None else voltage_budget
    solver = solve_distributed_cluster_intervals if distributed else solve_cluster_intervals
    rows: list[dict[str, object]] = []
    studies = {name: fleet.study for name, fleet in inputs.profiles}
    ports = prepared.ports
    if shaji_incomer_floor_mw is not None:
        index, = (i for i, region in enumerate(domain.regions) if region.region == "SHAJI")
        network = domain.regions[index].network
        identity = prepared.identities[index]
        meters = {line.branch_id: line.station_bus for line in studies["SHAJI"].daily_power_factor_lines}
        terminals = {
            (network.buses[line.parent], network.buses[line.child])
            for branch_id, line in zip(identity.branch_ids, network.branches, strict=True)
            if line.parent == network.slack and meters.get(branch_id) == network.buses[line.child]
        }
        port = ports[index]
        if len(terminals) != 3 or not terminals <= {(b.parent, b.child) for b in port.inputs.branches}:
            raise ValueError("expected three calibrated Sha Ji receiving terminals in the interval model")
        branches = tuple(
            replace(line, minimum_receiving_mw=shaji_incomer_floor_mw)
            if (line.parent, line.child) in terminals else line
            for line in port.inputs.branches
        )
        ports = (*ports[:index], replace(port, inputs=replace(port.inputs, branches=branches)), *ports[index + 1:])
    if audit_lines and {tie.name for tie in case.network.ties} != _TIE_METER_IDS.keys():
        raise ValueError("已登记的跨区联络及线路端映射与冻结案例不符。")
    for minute in (750, 1080):
        states = tuple(map(midpoint_state, cluster_continuation_box_at(proof, minute)))
        for choice in choices:
            start = monotonic()
            row: dict[str, object] = {
                "minute": minute, "objective": choice.mode, "voltage_budget_pu2": choice.voltage_budget_pu2,
            }
            plans: tuple[RegionalExecution, ...] = ()
            rejection_reason = ""
            try:
                plans = coordinate_fleet_window(
                    domain, ports, states, minute, seconds,
                    stop_period=minute // 15 + 1, objective=choice,
                    solver=solver,
                )
            except UncertifiedIntervalPlan as exc:
                rejection_reason = str(exc)
                row.update(ac_status="unproven", reason=rejection_reason)
            else:
                assert plans[0].joint_network_objectives is not None
                row.update(
                    ac_status="certified", solver_status=plans[0].solver_stop_reason,
                    metrics=plans[0].joint_network_objectives.model_dump(),
                    regional_pcc_plans={
                        plan.region: {"p_mw": plan.p_mw, "q_mvar": plan.q_mvar}
                        for plan in plans
                    },
                )
            row["planning_wall_seconds"] = monotonic() - start
            if execute_minutes and (choice.mode == "cost" or choice.voltage_budget_pu2 == executed_budget):
                line_meters = {
                    region.region: DailyLineMeter(
                        yanan_line_meter_points(region.region, studies[region.region].daily_power_factor_lines),
                        region.network, identity.branch_ids, studies[region.region].start, len(region.forecasts),
                    ) for region, identity in zip(domain.regions, prepared.identities, strict=True)
                } if audit_lines else None
                controller = ClusterSafetyController(domain, build_finite_backup=lambda _: proof)
                controller.minute = minute
                controller.states = states
                command = None
                if plans:
                    targets = tuple(TubeCommand(
                        p_mw=tuple(plan.resource_p_mw[r.resource_id][0] for r in region.devices.resources),
                        q_mvar=tuple(plan.resource_q_mvar[r.resource_id][0] for r in region.devices.resources),
                    ) for region, plan in zip(domain.regions, plans, strict=True))
                    projected = controller.commands_for_endpoints(targets)
                    command = tuple(
                        plan.nominal_commands[0] if plan.nominal_commands else proposal
                        for plan, proposal in zip(plans, projected, strict=True)
                    )
                samples: list[dict[str, object]] = []
                for t in range(minute, minute + 2):
                    step = controller.advance(
                        prepared.observe(t), command if t == minute else None,
                        rejection_reason if t == minute else "试验主动撤去候选，检查认证备用。",
                        external=prepared.external(t), scale_rejected_economic=True,
                    )
                    samples.append({
                        "minute": t, "source": step.source, "transition": step.external_continuation,
                        "reason": step.reason, "failure": controller.failure,
                        "pcc_p_mw": step.path.pcc_p_mw.model_dump(),
                        "pcc_q_mvar": step.path.pcc_q_mvar.model_dump(),
                        "metrics": meter_cluster_minute(
                            step, domain.regions, studies, line_meters=line_meters
                        ).model_dump(),
                    })
                    if controller.failure:
                        break
                row["short_execution"] = samples
                if line_meters is not None:
                    row["line_metering"] = {
                        region: meter.result().model_dump(mode="json") for region, meter in line_meters.items()
                    }
            rows.append(row)
    return {
        "scope": "nominal_15_minute_plans", "input_sha256": CALIBRATED_INPUT,
        "proof_sha256": sha256(raw).hexdigest(), "physical_context_id": domain.context_id,
        "code_sha256": frozen.code_sha256, "runtime": frozen.runtime_versions,
        "experiment_sha256": experiment_hash,
        "sampling": {**sampling.model_dump(), "step_seconds": sampling.step_seconds},
        "startup_solver_seconds": STARTUP_SOLVER_SECONDS, "solver_seconds": seconds,
        "distributed": distributed, "windows": rows,
        "finite_affine_ac": domain.policy.finite_affine_ac,
        **({"shaji_incomer_floor_mw": shaji_incomer_floor_mw} if shaji_incomer_floor_mw is not None else {}),
        **({"tie_metering": [{
            **tie.model_dump(mode="json"),
            "profile_connection": "separate_regional_networks",
            "first_meter_branch_id": _TIE_METER_IDS[tie.name][0],
            "second_meter_branch_id": _TIE_METER_IDS[tie.name][1],
        } for tie in case.network.ties], "line_sign": "import_to_station_positive"} if audit_lines else {}),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--proof", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--solver-seconds", type=float, default=15)
    parser.add_argument("--execute-two-minutes", action="store_true", help="sample the cost and selected plans")
    parser.add_argument("--distributed", action="store_true", help="offer-based separate regional SCIP models")
    parser.add_argument("--voltage-budget", type=float, help="compare cost against loss at this voltage budget (pu²)")
    parser.add_argument("--audit-lines", action="store_true", help="meter the modeled line terminals during execution")
    parser.add_argument("--shaji-incomer-floor-mw", type=float, help="Sha Ji nominal child-terminal import floor (MW)")
    parser.add_argument("--replay-finite-box", action="store_true", help="use the physical context of a saved whole-box proof")
    args = parser.parse_args()
    args.output.write_text(
        json.dumps(
            measure(args.catalog, args.proof, args.solver_seconds, execute_minutes=args.execute_two_minutes,
                    distributed=args.distributed, voltage_budget=args.voltage_budget, audit_lines=args.audit_lines,
                    shaji_incomer_floor_mw=args.shaji_incomer_floor_mw, replay_finite_box=args.replay_finite_box),
            ensure_ascii=False, indent=2,
        ) + "\n",
        encoding="utf-8",
    )
