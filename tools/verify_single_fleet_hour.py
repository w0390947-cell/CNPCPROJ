"""Verify a frozen interval profile with the ordinary single-grid minute controller."""

from argparse import ArgumentParser
from hashlib import sha256
from json import dumps
from math import hypot
from pathlib import Path

from oilfield_energy.bootstrap.adapters.single_fleet_input import (
    prepare_interval_profile,
)
from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.single_planning import single_execution_policy
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.workflows.research_case.contracts_hour import HourStudyInput
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkInventory
from oilfield_energy.workflows.single_execution.api import (
    run_unified_feedback,
    verify_unified_execution,
)
from oilfield_energy.workflows.single_execution.contracts import (
    UnifiedExecution,
)


def prepare(study: HourStudyInput, inventory: NetworkInventory):
    installed_candidates = [
        region
        for region in inventory.regions
        if {r.id for r in region.resources}
        == {r.id for r in (*study.wind, *study.pv, *study.storage)}
    ]
    if len(installed_candidates) != 1:
        raise ValueError("frozen profile must match one installed device fleet")
    region = installed_candidates[0]
    initial, ports, _ = prepare_interval_profile(study, region)
    return initial, ports


def summarize(run: UnifiedExecution) -> dict:
    models = run.domain.devices.resources
    steps = run.steps
    last = steps[-1].after if steps else run.initial
    network = [s.cycle_evidence.endpoint_network for s in steps]
    samples = [
        point
        for s in steps
        if s.simulation is not None
        for point in s.simulation.network
    ]
    return {
        "status": run.status,
        "joint_safety_and_tracking_passed": (
            run.status == "passed"
            and run.tracking_status == "passed"
            and run.target_admission_status == "passed"
        ),
        "reason": run.reason,
        "minutes": len(steps),
        "sampled_ac_checks": len(samples),
        "certified_sampled_ac_checks": sum(s.status == "certified" for s in samples),
        "maximum_sampled_branch_loading_pu": max(
            (
                use / branch.rating_mva
                for sample in samples
                for use, branch in zip(
                    sample.branch_mva_upper, run.domain.network.branches
                )
            ),
            default=None,
        ),
        "tracking": run.tracking_status,
        "target_admissions": [
            {
                "minute": a.start_step,
                "accepted": a.accepted,
                "reason": a.reason,
                "target_p_mw": a.requested_p_mw,
                "target_q_mvar": a.requested_q_mvar,
            }
            for a in run.target_admissions
        ],
        "solver": [p.result.solver_stop_reason for p in run.economic_proposals],
        "rolling_checks": [
            {
                "minute": row.step,
                "disposition": row.disposition,
                "reason": row.proposal_reason,
            }
            for row in steps
            if row.step % run.update_steps == 0
        ],
        "voltage_pu": [
            min(v.low for n in network for v in n.voltage_bounds),
            max(v.high for n in network for v in n.voltage_bounds),
        ]
        if network
        else None,
        "pcc_import_mw": [
            min(n.pcc_p_mw.low for n in network),
            max(n.pcc_p_mw.high for n in network),
        ]
        if network
        else None,
        "minimum_pcc_pf": min(
            n.pcc_p_mw.low
            / hypot(n.pcc_p_mw.low, max(abs(n.pcc_q_mvar.low), abs(n.pcc_q_mvar.high)))
            for n in network
            if n.pcc_p_mw.low > 0
        )
        if network and any(n.pcc_p_mw.low > 0 for n in network)
        else None,
        "storage": {
            model.resource_id: {
                "initial_mwh": run.initial.storage_energy_mwh[model.resource_id],
                "final_mwh": last.storage_energy_mwh[model.resource_id],
                "final_minus_initial_mwh": (
                    last.storage_energy_mwh[model.resource_id]
                    - run.initial.storage_energy_mwh[model.resource_id]
                ),
                "minimum_mw": min(s.after.p_mw[i] for s in steps),
                "maximum_mw": max(s.after.p_mw[i] for s in steps),
            }
            for i, model in enumerate(models)
            if model.kind == "storage" and steps
        },
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--verify-replay", action="store_true")
    args = parser.parse_args()
    raw = args.profile.read_bytes()
    study = HourStudyInput.model_validate_json(raw)
    inventory = args.inventory.read_bytes()
    if sha256(inventory).hexdigest() != study.source_pack_sha256:
        raise ValueError("inventory SHA-256 differs from the frozen profile")
    initial, ports = prepare(study, NetworkInventory.model_validate_json(inventory))
    digest = source_digest()
    run = run_unified_feedback(
        ports.domain,
        initial,
        total_steps=len(ports.domain.forecasts),
        update_steps=study.step_minutes,
        initial_target=(0, 0),
        observe=ports.domain.forecasts.__getitem__,
        propose=ports.propose,
        progress=lambda n: print(f"{n} minutes completed", flush=True)
        if n % study.step_minutes == 0
        else None,
    )
    if source_digest() != digest:
        raise RuntimeError(
            "source changed during verification; rerun to obtain evidence"
        )
    receipt = summarize(run)
    dynamics = single_execution_policy().dynamic_tracking
    assert dynamics is not None
    receipt.update(
        {
            "start": study.start.isoformat(),
            "source_case": study.source_case_id,
            "profile_sha256": sha256(raw).hexdigest(),
            "source_sha256": digest,
            "runtime_versions": research_runtime(),
            "frozen_assumptions": study.assumptions,
            "response_assumptions": {
                "wind_and_storage_p_time_constant_minutes": dynamics.time_constant_minutes,
                "pv_p_time_constant_minutes": dynamics.pv_time_constant_minutes,
                "q_time_constant_minutes": dynamics.time_constant_minutes,
                "active_ramp_mw_per_minute": dynamics.p_ramp_mw_per_minute,
                "active_ramp_allocation": "Split evenly across wind, by installed power across PV, and available to each PCS",
                "aggregate_reactive_ramp_mvar_per_minute": dynamics.q_ramp_mvar_per_minute,
                "power_settling": "0.0001 MW/Mvar except 1e-12 MW for PCS P",
                "tracking_deadline_minutes": ports.domain.response_steps,
                "tracking_bands": [ports.domain.p_band_mw, ports.domain.q_band_mvar],
                "initial_and_terminal_command": "First-interval renewable P at startup; minimum forecast P for safe tail; zero Q and idle PCS",
                "converter_rating": "Nameplate MW equals MVA for this active-only profile; reactive commands are disabled as declared",
                "observations": "Held 15-minute study loads and renewable ceilings, with no additional disturbance or field telemetry",
                "terminal_energy": "Only explicitly declared storage targets constrain terminal energy",
            },
        }
    )
    args.output.mkdir(parents=True, exist_ok=True)
    result = args.output / "execution.json"
    result.write_text(run.model_dump_json(), encoding="utf-8")
    if args.verify_replay:
        verify_unified_execution(
            UnifiedExecution.model_validate_json(result.read_bytes())
        )
        receipt["mathematical_replay"] = "passed"
    (args.output / "summary.json").write_text(
        dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if (
        run.status != "passed"
        or run.tracking_status != "passed"
        or run.target_admission_status != "passed"
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
