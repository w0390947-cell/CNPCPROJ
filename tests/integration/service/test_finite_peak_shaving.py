"""Peak shaving needs a certified continuation only through the selected end."""

from dataclasses import replace

import pytest

from oilfield_energy.modules.studies.contracts import DeviceCommandEvent, RandomExecutionEvent
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.workflows.single_execution.api import (
    UnifiedSingleController, certify_unified_terminal, run_unified_feedback, verify_unified_execution,
)
from tests.integration.service.test_storage_energy_events import energy_profiles


def peak_shaving(periods, *, initial_mwh=1.0, target=None, command=None, disturbances=(), hour=11):
    profile = energy_profiles(periods)[1][0][1]
    study = profile.study
    study = study.model_copy(update={
        "start": study.start.replace(hour=hour, minute=15),
        "pcc_max_mw": 2.0, "p_load_mw": ((1.5,),) + ((2.25,),) * (periods - 1),
        "rolling_horizon_intervals": 1,
        "storage": (study.storage[0].model_copy(update={"initial_mwh": initial_mwh}),),
    })
    events = () if target is None else (
        profile.storage_energy_events[0].model_copy(update={
            "deadline_minute": target[0], "target_mwh": target[1], "tolerance_mwh": 0.05,
        }),
    )
    return run_simulation(ResearchSimulationRequest(
        region="A", steps=periods, sample_step_seconds=10,
        disturbance={"load_fraction": 0, "renewable_fraction": 0},
    ), input_case=replace(profile, study=study, storage_energy_events=events, execution_events=disturbances,
                          device_command_events=(command,) if command is not None else ()))


@pytest.mark.parametrize("periods,hour,end_target", [(4, 11, False), (3, 19, True)])
def test_peak_shaving_runs_to_selected_end_and_replays(periods, hour, end_target):
    result = peak_shaving(periods, target=(periods * 15, 0.72) if end_target else None, hour=hour)
    proof = result.single_execution.unified
    end = periods * 15
    start = result.single_execution.initial_network.start
    assert (start.hour, start.minute) == (hour, 15)
    assert result.executive_summary.overall_passed, proof.reason
    assert len(proof.steps) == end and proof.status == "passed"
    assert proof.domain.finite_backup is not None
    assert not proof.terminal_proof_digest
    assert len(proof.domain.finite_backup.commands) == end
    assert all(p.start_step + len(p.commands) == end for p in proof.plans)
    assert proof.steps[-1].after.p_mw[0] >= 0.25
    for row in proof.steps:
        assert 0.2 <= row.after.storage_energy_mwh["pcs_a"] <= 2.0
        assert row.cycle_evidence.path_network.certified
        assert all(s.status == "certified" and s.pcc_p_mw.high <= 2.0 for s in row.simulation.network)
    if end_target:
        assert proof.hard_task.guarantee == "maintained" and proof.hard_task.outcome == "met"
        assert result.storage_energy_event_results[0].status == "met"
    verify_unified_execution(type(proof).model_validate_json(proof.model_dump_json()))


def test_zero_disturbance_preserves_tracking_across_held_load_change():
    event = RandomExecutionEvent(
        event_type="random_disturbance", event_id="zero", target="a", start_second=20,
        end_second=40, seed=89, correlation_seconds=9, load_fraction=0, wind_fraction=0, pv_fraction=0,
    )
    control, changed = (peak_shaving(2, disturbances=events) for events in ((), (event,)))
    baseline, run = (result.single_execution.unified for result in (control, changed))
    assert len(run.steps) == len(baseline.steps) == 30
    assert [row.command for row in run.steps] == [row.command for row in baseline.steps]
    assert all(a.accepted for a in run.target_admissions) and run.target_admissions == baseline.target_admissions
    for original, actual in zip(baseline.steps, run.steps, strict=True):
        assert (actual.pcc_p_mw, actual.pcc_q_mvar, actual.tracking_certified) == (
            original.pcc_p_mw, original.pcc_q_mvar, original.tracking_certified,
        )
    for proof in (baseline, run):
        closing, opening = proof.steps[14:16]
        assert closing.pcc_p_mw.low == pytest.approx(1.5 - closing.after.p_mw[0])
        right = closing.simulation.network[-1]
        assert right.status == "certified" and right.pcc_p_mw.low == pytest.approx(closing.pcc_p_mw.low + 0.75)
        assert right.pcc_p_mw == opening.simulation.network[0].pcc_p_mw
        assert proof.tracking_status == "passed"
        verify_unified_execution(type(proof).model_validate_json(proof.model_dump_json()))
    assert control.executive_summary.overall_passed and changed.executive_summary.overall_passed
    archive = run.model_dump()
    archive["steps"][14]["pcc_p_mw"] = archive["steps"][14]["simulation"]["network"][-1]["pcc_p_mw"]
    with pytest.raises(ValueError, match="external execution differs from its recorded path"):
        type(run).model_validate(archive)


def test_stored_suffix_survives_planner_failure_and_expires():
    proof = peak_shaving(2).single_execution.unified
    domain = proof.domain
    with pytest.raises(ValueError, match="PCC import"):
        certify_unified_terminal(domain)

    def failed_plan(step, state):
        raise ValueError("test rolling planner unavailable")

    run = run_unified_feedback(
        domain, proof.initial, total_steps=30, update_steps=15, initial_target=(1.5, 0.0),
        observe=lambda k: domain.forecasts[k], propose=failed_plan, progress=None, live=None,
    )
    assert run.status == "passed" and len(run.steps) == 30
    assert all(row.disposition == "backup" for row in run.steps)
    assert run.tracking_status != "passed"
    verify_unified_execution(run)
    controller = UnifiedSingleController(domain, proof.initial)
    for row in run.steps:
        controller.advance(row.observed, context_id=domain.context_id, target=(1.5, 0.0), proposal=None)
    with pytest.raises(ValueError, match="已到所选仿真结束时刻"):
        controller.advance(run.steps[-1].observed, context_id=domain.context_id, target=(1.5, 0.0), proposal=None)

    # A physically valid zero-power setpoint for the high-load minutes breaks the AC guarantee.
    damaged = domain.finite_backup.model_copy(update={
        "commands": domain.finite_backup.commands[:15] + (domain.terminal_command,) * 15,
    })
    with pytest.raises(ValueError, match="PCC import"):
        UnifiedSingleController(domain.model_copy(update={"finite_backup": damaged}), proof.initial)


def test_manual_charge_rejected_during_peak_and_midpoint_energy_checked():
    command = DeviceCommandEvent(
        event_type="device_pq_command", event_id="charge-on-peak", target="a", device_id="pcs_a",
        start_minute=15, validity_minutes=2, p_mw=-1, q_mvar=0,
    )
    excursion = RandomExecutionEvent(
        event_type="random_disturbance", event_id="brief-load-change", target="a", start_second=20,
        end_second=40, seed=89, correlation_seconds=9, load_fraction=0.01,
    )
    result = peak_shaving(2, target=(15, 0.94), command=command, disturbances=(excursion,))
    proof = result.single_execution.unified
    assert result.storage_energy_event_results[0].status == "met"
    assert proof.status == "passed" and len(proof.steps) == 30
    assert proof.steps[0].first_forecast_excursion is not None and proof.steps[0].external_continuation == "certified"
    assert any(p.start_step == 1 and len(p.commands) == 29 for p in proof.plans)
    receipts = [r for s in proof.steps for r in s.device_command_receipts]
    assert len(receipts) == 2 and all(r.status == "rejected" for r in receipts)
    check = proof.domain.finite_backup.checkpoints[0]
    assert check.minute == 15 and check.storage_id == "pcs_a"
    verify_unified_execution(proof)


def test_insufficient_stored_energy_cannot_start_peak_shaving():
    # Even charging at 0.5 MW for the first quarter hour leaves less than
    # the 0.1875 MWh required to supply the three high-load intervals.
    result = peak_shaving(4, initial_mwh=0.21)
    proof = result.single_execution.unified
    assert proof.status == "unproven" and proof.reason and not proof.steps and not proof.plans
    assert not result.executive_summary.overall_passed


def test_peak_shaving_command_preserves_future_energy_and_pcc_limit():
    command = DeviceCommandEvent(
        event_type="device_pq_command", event_id="discharge-before-target", target="a", device_id="pcs_a",
        start_minute=0, validity_minutes=15, p_mw=0.85, q_mvar=0,
    )
    result = peak_shaving(2, target=(15, 0.94), command=command)
    proof = result.single_execution.unified
    assert proof.domain.finite_backup is not None and proof.status == "passed"
    receipt = proof.steps[0].device_command_receipts[0]
    assert receipt.accepted and 0 < receipt.applied_p_mw < command.p_mw
    assert result.storage_energy_event_results[0].status == "met"
    assert all(r.cycle_evidence.path_network.certified and r.pcc_p_mw.high <= 2.0 for r in proof.steps)
    verify_unified_execution(proof)
