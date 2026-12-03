"""Compare objective settings on two 15-minute Yan'an plans from one saved safety proof."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import monotonic

from oilfield_energy.bootstrap.adapters.cluster_fleet import coordinate_fleet_window
from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import ClusterFleetProfile, _prepare_cluster_start
from oilfield_energy.bootstrap.adapters.cluster_objective_report import _meter_minute
from oilfield_energy.bootstrap.adapters.research_catalog import ResearchCatalog, freeze_network
from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.simulation_input import load_simulation_input
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective, UncertifiedIntervalPlan
from oilfield_energy.modules.resources.api import midpoint_state
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController, bind_cluster_domain, cluster_continuation_box_at,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence, RegionalExecution
from oilfield_energy.workflows.research_case.contracts_cluster_fleet import FrozenClusterFleetRun
from tools.install_yanan_cluster_objective import CALIBRATED_INPUT


def measure(catalog_dir: Path, proof_file: Path, seconds: float, *, execute_minutes: bool = False) -> dict:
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
    sampling = SecondInputPolicy()
    prepared = _prepare_cluster_start(
        inputs.profiles, import_limit_mw=inputs.import_limit_mw, min_power_factor=inputs.min_power_factor,
        storage_enabled=True, solver_seconds=seconds, external_policy=sampling,
        startup_generation_fraction=inputs.startup_generation_fraction, backup_mode=inputs.backup_mode,
    )
    domain = bind_cluster_domain(prepared.domain)
    raw = proof_file.read_bytes()
    saved = ClusterSafetyEvidence.model_validate_json(raw)
    proof = saved.initial_continuation
    if proof is None or proof.context_id != domain.context_id or proof.valid_until_minute != 1440:
        raise ValueError("后备证据的物理上下文或全天时间轴与当前模型不一致")
    choices = (
        ClusterIntervalObjective("cost"), ClusterIntervalObjective("voltage"), ClusterIntervalObjective("loss"),
        *(ClusterIntervalObjective("loss", budget) for budget in (0.0125, 0.015, 0.018, 0.0215)),
    )
    rows = []
    studies = {name: fleet.study for name, fleet in inputs.profiles}
    for minute in (750, 1080):
        states = tuple(map(midpoint_state, cluster_continuation_box_at(proof, minute)))
        for choice in choices:
            start = monotonic()
            row = {
                "minute": minute, "objective": choice.mode, "voltage_budget_pu2": choice.voltage_budget_pu2,
            }
            plans: tuple[RegionalExecution, ...] = ()
            try:
                plans = coordinate_fleet_window(
                    domain, prepared.ports, states, minute, seconds,
                    stop_period=minute // 15 + 1, objective=choice,
                )
            except UncertifiedIntervalPlan as exc:
                row.update(ac_status="unproven", reason=str(exc))
            else:
                assert plans[0].joint_network_objectives is not None
                row.update(
                    ac_status="certified", solver_status=plans[0].solver_stop_reason,
                    metrics=plans[0].joint_network_objectives.model_dump(),
                )
            row["planning_wall_seconds"] = monotonic() - start
            if execute_minutes and (choice.mode == "cost" or choice.voltage_budget_pu2 == 0.015):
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
                samples = []
                for t in range(minute, minute + 2):
                    step = controller.advance(
                        prepared.observe(t), command if t == minute else None,
                        row.get("reason", "") if t == minute else "试验主动撤去候选，检查认证备用。",
                        external=prepared.external(t), scale_rejected_economic=True,
                    )
                    samples.append({
                        "minute": t, "source": step.source, "transition": step.external_continuation,
                        "reason": step.reason, "failure": controller.failure,
                        "metrics": _meter_minute(step, domain.regions, studies).model_dump(),
                    })
                    if controller.failure:
                        break
                row["short_execution"] = samples
            rows.append(row)
    return {
        "scope": "nominal_15_minute_plans", "input_sha256": CALIBRATED_INPUT,
        "proof_sha256": sha256(raw).hexdigest(), "physical_context_id": domain.context_id,
        "code_sha256": frozen.code_sha256, "runtime": runtime,
        "sampling": {**sampling.model_dump(), "step_seconds": sampling.step_seconds},
        "solver_seconds": seconds, "windows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--proof", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--solver-seconds", type=float, default=15)
    parser.add_argument("--execute-two-minutes", action="store_true", help="sample the cost and selected plans")
    args = parser.parse_args()
    args.output.write_text(
        json.dumps(
            measure(args.catalog, args.proof, args.solver_seconds, execute_minutes=args.execute_two_minutes),
            ensure_ascii=False, indent=2,
        ) + "\n",
        encoding="utf-8",
    )
