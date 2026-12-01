"""Fairness contracts and failure branches, not publication experiment results."""

import pytest

from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
from oilfield_energy.modules.resources.api import (
    execute_tube_command,
    point_box,
    propagate_device_command,
)
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.baseline_study.api import (
    DEADLINE_RESULT_POLICY,
    LibraryController,
    TaskLedger,
    advance_object,
    build_path,
    daily_shapes,
    evaluate_run,
    held_disturbances,
    paired_mean_interval,
    recovery_scan,
    replay_study,
    run_study,
    task_proofs,
    zero_failure_upper_bound,
)
from oilfield_energy.workflows.baseline_study.budget import Budget
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    DeadlineTask,
    Decision,
    Frame,
    StudyInput,
)
from oilfield_energy.workflows.cluster_execution.api import (
    certify_cluster_physical_step,
    certify_full_reserve_box,
)
from tests.support.baseline_study import small_study


def test_early_recovery_does_not_cancel_deadline_and_enhancement_keeps_old_task():
    task = DeadlineTask(
        task_id="old",
        region="A",
        direction="up",
        released_minute=0,
        deadline_minute=2,
        required_mw=0.05,
    )
    extra = task.model_copy(
        update={
            "task_id": "enhanced",
            "released_minute": 1,
            "required_mw": 0.055,
            "replaces_task_id": "old",
        }
    )
    ledger = TaskLedger((task, extra))
    ledger.observe(0, {"old": ("passed", "")})
    assert len(ledger.active(1)) == 2
    ledger.observe(2, {"old": ("failed", "counterexample"), "enhanced": ("unknown", "no proof")})
    result = ledger.results()
    assert result[0].first_full_minute == 0 and result[0].deadline_verdict == "failed"
    assert result[1].deadline_verdict == "unknown"
    ledger.observe(3, {})
    assert ledger.results() == result


def test_missed_deadline_reason_is_sealed_and_clock_still_advances():
    task = small_study(1).tasks[0]
    ledger = TaskLedger((task,))
    ledger.observe(2, {})
    sealed = ledger.results()
    assert sealed[0].deadline_verdict == "unknown"
    assert sealed[0].reason == "original deadline was not observed"
    ledger.observe(3, {task.task_id: ("passed", "late evidence")})
    assert ledger.results() == sealed
    with pytest.raises(ValueError, match="clock moved backwards"):
        ledger.observe(2, {})


def test_deadline_reason_replay_preserves_legacy_and_checks_new_records():
    study = small_study(2)
    study = study.model_copy(
        update={"tasks": (study.tasks[0].model_copy(update={"deadline_minute": 1}),)}
    )
    result = run_study(
        study,
        "B3-common",
        select_library,
        lambda frame, seconds: CandidateProposal(commands=study.terminal, source="fixture"),
    )
    assert result.tasks[0].deadline_verdict == "passed"
    assert result.tasks[0].reason != "no full-call evidence"
    assert replay_study(study, result) == 2
    altered = result.model_copy(
        update={
            "tasks": (
                result.tasks[0].model_copy(update={"reason": "no full-call evidence"}),
            )
        }
    )
    with pytest.raises(ValueError, match="task first recovery/deadline record differs"):
        replay_study(study, altered)
    legacy = altered.model_copy(
        update={
            "effective_configuration": tuple(
                item for item in result.effective_configuration if item != DEADLINE_RESULT_POLICY
            )
        }
    )
    assert replay_study(study, legacy) == 2


def test_scip_library_optimum_matches_exhaustive_selection():
    answer = select_library((9.0, 1.0, 3.0), (True, False, True), 5)
    assert answer.index == 2 and answer.upper_bound == answer.lower_bound == 3
    assert select_library((1.0,), (False,), 5).index is None


@pytest.mark.parametrize("method", ["P-common", "B1-common", "B2-common", "B3-common"])
def test_methods_run_own_plant_and_preserve_deadline(method):
    study = small_study()
    result = run_study(
        study,
        method,
        select_library,
        lambda frame, seconds: CandidateProposal(commands=study.terminal, source="fixture"),
        unavailable_minutes=frozenset({1}),
    )
    assert len(result.steps) == 2
    assert result.steps[1].decision.source in ("backup", "terminal")
    assert result.tasks[0].deadline_verdict == "passed"
    assert result.publication_ready is False
    assert result.total_cost_cny is not None
    assert StudyInput.model_validate_json(study.model_dump_json()) == study


def test_b2_modifies_candidate_without_adding_deadline_requirement():
    study = small_study()
    impossible = study.tasks[0].model_copy(update={"required_mw": 99})
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=(impossible,),
        observed=study.observations[0],
    )
    c = LibraryController(
        study,
        "B2-common",
        select_library,
        lambda frame, seconds: CandidateProposal(
            commands=(TubeCommand(p_mw=(99,), q_mvar=(0,)),), source="fixture"
        ),
    )
    decision = c.decide(frame)
    assert decision.source == "corrected" and decision.command is not None
    path = build_path(study, frame, (study.terminal,))
    assert task_proofs(study, path, frame.tasks, "B2-common", Budget(30)) == ()
    assert task_proofs(study, path, frame.tasks, "B3-common", Budget(30))[0].verdict == "unknown"


def test_full_box_contains_return_and_rejects_missing_return_budget():
    study = small_study()
    boxes = tuple(point_box(r.initial) for r in study.domain.regions)
    proof = certify_full_reserve_box(study.domain, boxes, 2, study.terminal)
    assert proof.successor.start_minute == proof.end_minute
    assert proof.successor.steps
    short = study.domain.model_copy(
        update={"policy": study.domain.policy.model_copy(update={"maximum_return_minutes": 1})}
    )
    with pytest.raises(ValueError):
        certify_full_reserve_box(short, boxes, 2, study.terminal)


def test_emergency_advances_unsafe_energy_and_keeps_failure():
    study = small_study(energy=0.5)
    state = study.domain.regions[0].initial.model_copy(update={"p_mw": (1.5,)})
    frame = Frame(minute=0, states=(state,), tasks=(), observed=study.observations[0])
    decision = Decision(
        method="B3-common",
        minute=0,
        command=None,
        source="emergency",
        elapsed_seconds=0,
        library_id="test",
        options_built=0,
    )
    row = advance_object(study, frame, decision)
    assert row.after[0].energy_mwh < 0.5
    assert row.service_withdrawn and row.physical_verdict == "failed"
    assert row.purchase_cny is not None
    assert row.max_energy_excess_mwh > 0
    assert row.sampled_violation_seconds > 0 and len(row.samples) == 61


def test_raw_object_and_checked_executor_share_physics_but_not_permission():
    study = small_study()
    r = study.domain.regions[0]
    u = study.prefixes[1][0][0]
    assert propagate_device_command(r.devices, r.initial, u) == execute_tube_command(
        r.devices, r.initial, u
    )
    unsafe = r.initial.model_copy(update={"energy_mwh": 0.49})
    assert propagate_device_command(r.devices, unsafe, study.terminal[0]).energy_mwh == 0.49
    with pytest.raises(ValueError):
        execute_tube_command(r.devices, unsafe, study.terminal[0])


def test_shared_physical_checker_does_not_restore_legacy_task_gate():
    study = small_study(energy=0.5)
    boxes = tuple(point_box(r.initial) for r in study.domain.regions)
    assert certify_cluster_physical_step(study.domain, boxes, study.terminal, 30)


def test_saved_deadline_proof_and_actual_bill_cannot_be_replaced_by_pass_flags():
    study = small_study(1)
    result = run_study(
        study,
        "B3-common",
        select_library,
        lambda frame, seconds: CandidateProposal(commands=study.terminal, source="fixture"),
    )
    assert replay_study(study, result) == 1
    altered = result.model_copy(
        update={"tasks": (result.tasks[0].model_copy(update={"deadline_witness": None}),)}
    )
    with pytest.raises(ValueError, match="full witness"):
        replay_study(study, altered)
    with pytest.raises(ValueError, match="total bill"):
        replay_study(study, result.model_copy(update={"total_cost_cny": 0.0}))


def test_statistics_use_paired_runs_and_frozen_seed_families():
    assert paired_mean_interval((2.0, 4.0), (1.0, 3.0), seed=1, draws=100) == (
        1.0,
        1.0,
        1.0,
    )
    assert zero_failure_upper_bound(300) == pytest.approx(0.00993608194)
    study = small_study()
    a = held_disturbances(study.domain, 4, seed=10001, family=2)
    assert a == held_disturbances(study.domain, 4, seed=10001, family=2)
    assert len(recovery_scan()) * 2 == 1500
    assert daily_shapes(0, 0)[1] == daily_shapes(23, 0)[1] == 0
    assert daily_shapes(12, 0)[1] == pytest.approx(0.8)


def test_off_update_deadline_is_audited_and_missing_path_proof_rejected():
    study = small_study(2)
    study = study.model_copy(
        update={"settings": study.settings.model_copy(update={"planning_interval_minutes": 5})}
    )
    result = run_study(
        study,
        "B3-common",
        select_library,
        lambda frame, seconds: CandidateProposal(commands=study.terminal, source="fixture"),
    )
    assert result.steps[1].decision.source in ("backup", "terminal")
    assert result.tasks[0].evaluated_minute == 2
    assert result.tasks[0].deadline_verdict == "passed"
    summary = evaluate_run(study, result)
    assert summary.deadline_passed == 1 and summary.physical_failed_minutes == 0
    assert summary.complete_bill_cny == result.total_cost_cny
    bad_step = result.steps[0].model_copy(
        update={"decision": result.steps[0].decision.model_copy(update={"deadline_proofs": ()})}
    )
    with pytest.raises(ValueError, match="missing original deadline"):
        replay_study(study, result.model_copy(update={"steps": (bad_step, *result.steps[1:])}))


def test_three_region_ac_trace_and_full_contract_smoke():
    from oilfield_energy.workflows.cluster_execution.api import ClusterSafetyController
    from tests.support.cluster_safety import observed, safety_domain

    domain = safety_domain()
    terminal = ClusterSafetyController(domain).plan.terminal_commands
    template = small_study(1)
    study = StudyInput(
        run_id="three-region-ac",
        seed=10001,
        domain=domain,
        terminal=terminal,
        prefixes=((terminal,),),
        tasks=tuple(
            DeadlineTask(
                task_id=r.region,
                region=r.region,
                direction="up",
                released_minute=0,
                deadline_minute=1,
                required_mw=r.required_reserve_mw,
            )
            for r in domain.regions
        ),
        observations=(observed(domain),),
        prices_cny_per_mwh=(280,),
        settings=template.settings,
        candidate_source="explicit terminal fixture",
    )
    result = run_study(
        study,
        "B3-common",
        select_library,
        lambda frame, seconds: CandidateProposal(commands=terminal, source="fixture"),
    )
    assert replay_study(study, result) == 1
    assert all(t.deadline_verdict == "passed" for t in result.tasks)
    assert all(n is not None and n.sending_mva for n in result.steps[0].samples[0].networks)


@pytest.mark.parametrize("method", ["P-common", "B1-common", "B3-common"])
@pytest.mark.parametrize("new_evidence", ["unproven", "timeout", "passed"])
def test_unproven_new_task_preserves_old_path_and_deadline(method, new_evidence, monkeypatch):
    from oilfield_energy.workflows.baseline_study import controller

    study = small_study(2)
    old = study.tasks[0]
    extra = old.model_copy(
        update={
            "task_id": "enhanced",
            "released_minute": 1,
            "required_mw": 99 if new_evidence == "unproven" else old.required_mw,
            "replaces_task_id": old.task_id,
        }
    )
    study = StudyInput.model_validate(study.model_copy(update={"tasks": (old, extra)}).model_dump())
    if new_evidence == "timeout":

        def exhausted(*args, **kwargs):
            raise TimeoutError("new-task evidence budget exhausted")

        monkeypatch.setattr(controller, "task_proofs", exhausted)
    result = run_study(
        study,
        method,
        select_library,
        lambda frame, seconds: CandidateProposal(commands=study.terminal, source="fixture"),
        unavailable_minutes=frozenset({1}),
    )
    retained, fallback = (row.decision for row in result.steps)
    assert fallback.source in ("backup", "terminal")
    assert fallback.path == retained.path
    proofs = {p.task_id: p for p in fallback.deadline_proofs}
    assert proofs[old.task_id].verdict == "passed"
    assert proofs[extra.task_id].verdict == ("passed" if new_evidence == "passed" else "unknown")
    assert result.tasks[0].deadline_verdict == "passed"
    if new_evidence == "unproven":
        assert result.tasks[1].deadline_verdict == "unknown"
    assert replay_study(study, result) == 2
    corrupted = result.steps[1].model_copy(
        update={
            "decision": fallback.model_copy(update={"deadline_proofs": (proofs[extra.task_id],)})
        }
    )
    with pytest.raises(ValueError, match="missing original deadline"):
        replay_study(study, result.model_copy(update={"steps": (result.steps[0], corrupted)}))


@pytest.mark.parametrize("method", ["P-common", "B1-common", "B2-common", "B3-common"])
def test_actual_service_requires_terminal_standby(method):
    from oilfield_energy.workflows.baseline_study.services import service_admission

    study = small_study()
    states = (study.domain.regions[0].initial.model_copy(update={"p_mw": (-0.01,)}),)
    frame = Frame(minute=0, states=states, tasks=(), observed=study.observations[0])
    # This state has the full reserve capability, but has not settled to standby.
    assert certify_full_reserve_box(
        study.domain, tuple(point_box(s) for s in states), 0, study.terminal
    )
    with pytest.raises(ValueError, match="standby"):
        service_admission(study, frame, method)
