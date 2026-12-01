"""Existing finite-library cases, service behavior and legacy preparation compatibility."""

from dataclasses import replace

import pytest

from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
from oilfield_energy.bootstrap.adapters.baseline_planner import HierarchicalCandidate
from oilfield_energy.bootstrap.adapters.phase_one_inputs import prepare_phase_scenario
from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.baseline_study.api import (
    advance_object,
    phase_one_catalog,
    temporal_prefixes,
    verify_common_strength,
    service_offers,
    run_study,
    replay_study,
    evaluate_run,
)
from oilfield_energy.workflows.baseline_study.checks import trial_step
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    Decision,
    Frame,
    StudyInput,
    TemporalPrefixFamily,
)
from oilfield_energy.workflows.baseline_study.contracts_experiment import (
    ExperimentFault,
)
from oilfield_energy.workflows.baseline_study.events import with_released_forecast
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain
from tests.support.baseline_study import small_study
from tests.support.baseline_planner import planner_fixture


def initial(study):
    return Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )


def proposal(study):
    return lambda frame, seconds: CandidateProposal(
        commands=study.terminal, source="explicit-smoke"
    )


def test_temporal_family_covers_switches_and_is_nested_without_truncation():
    _, domain, _ = planner_fixture()
    coarse = temporal_prefixes(domain, TemporalPrefixFamily(block_minutes=(1,)))
    fine = temporal_prefixes(domain, TemporalPrefixFamily(block_minutes=(1, 2)))
    assert set(coarse) < set(fine)
    assert any(len(p) == 2 and p[0] != p[1] for p in coarse)
    anchor = tuple(
        TubeCommand(p_mw=r.initial.p_mw, q_mvar=r.initial.q_mvar)
        for r in domain.regions
    )
    assert any(
        any(u.q_mvar != a.q_mvar for u, a in zip(p[0], anchor, strict=True))
        for p in coarse
        if p
    )
    assert any(
        any(
            any(
                x.kind in ("wind", "pv") and u.p_mw[i] != a.p_mw[i]
                for i, x in enumerate(r.devices.resources)
            )
            for r, u, a in zip(domain.regions, p[0], anchor, strict=True)
        )
        for p in coarse
        if p
    )
    with pytest.raises(ValueError, match="no silent truncation"):
        temporal_prefixes(domain, TemporalPrefixFamily(max_prefixes=2))


def test_exhaustive_strength_reference_agrees_with_all_four_selectors():
    study = small_study(1)
    report = verify_common_strength(
        study, initial(study), proposal(study)(None, 30), select_library, seconds=30
    )
    assert report.accepted and len(report.checks) == 4
    assert all(c.verdict == "passed" for c in report.checks)
    assert report.checks[-1].selected_gap_cny == pytest.approx(0)
    assert not report.publication_ready


def test_strength_oracle_rejects_a_bad_selector_and_missing_obligation():
    from oilfield_energy.workflows.baseline_study.contracts import Selection

    study = small_study(1)
    frame = initial(study)

    def worst(costs, allowed, seconds):
        i = max(
            (i for i, ok in enumerate(allowed) if ok),
            key=lambda i: costs[i],
            default=None,
        )
        return Selection(index=i, status="deliberately-wrong")

    report = verify_common_strength(
        study, frame, proposal(study)(frame, 30), worst, seconds=30
    )
    assert not report.accepted and report.checks[-1].verdict == "failed"
    with pytest.raises(ValueError, match="original obligation"):
        verify_common_strength(
            study,
            frame.model_copy(update={"tasks": ()}),
            proposal(study)(frame, 30),
            select_library,
            seconds=30,
        )


def test_strength_cli_saves_reviewable_reference_without_closed_loop(
    tmp_path, monkeypatch
):
    import sys
    from oilfield_energy.bootstrap import baseline_study
    from oilfield_energy.workflows.baseline_study.contracts import StrengthReport

    source = tmp_path / "input.json"
    source.write_text(small_study(1).model_dump_json(), encoding="utf-8")
    output = tmp_path / "strength"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "baseline-study",
            str(source),
            "--output",
            str(output),
            "--verify-strength-only",
            "--audit-budget-seconds",
            "30",
        ],
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("strength verification must not run the object")

    monkeypatch.setattr(baseline_study, "run_study", forbidden)
    baseline_study.main()
    report = StrengthReport.model_validate_json(
        (output / "strength.json").read_text(encoding="utf-8")
    )
    assert report.accepted and len(report.checks) == 4
    assert not (output / "P-common.json").exists()


def test_frozen_catalog_retains_hard_case_and_absolute_clocks():
    catalog = {c.case_id: c for c in phase_one_catalog()}
    assert len(catalog) == 22
    e1 = next(c for c in catalog.values() if c.experiment == "E1")
    assert e1.execution_minutes == 60 and e1.update_minutes == 15 and not e1.low_energy
    restricted = next(c for c in catalog.values() if c.branch_limit_mva == 2.5)
    assert restricted.cluster_limit_mw == 20 and restricted.low_energy
    e3 = next(
        c for c in catalog.values() if c.experiment == "E3" and c.deadline_minute == 17
    )
    assert e3.update_minutes == 5 and [r.minute for r in e3.releases] == [4, 9]
    faults = [
        c.faults[0]
        for c in catalog.values()
        if c.experiment == "E4" and c.faults[0].kind == "decision_timeout"
    ]
    assert {f.end_minute - f.start_minute for f in faults} == {1, 5, 10, 20}
    assert all(f.start_minute == 5 for f in faults)


def test_phase_e3_assembly_forecast_causality_and_original_deadline():
    spec = next(
        c
        for c in phase_one_catalog()
        if c.experiment == "E3" and c.deadline_minute == 17
    )
    recipe, study = prepare_phase_scenario(spec, "full", 10001)
    assert study.domain.pf_target == 0.95
    from oilfield_energy.bootstrap.adapters.baseline_inputs import recipe_case
    from oilfield_energy.bootstrap.adapters.baseline_planner import candidate_for_study

    candidate = candidate_for_study(recipe_case(recipe), recipe.planner, study)
    frame = initial(study)
    assert with_released_forecast(study, frame).forecast_release is None
    frame = with_released_forecast(study, frame.model_copy(update={"minute": 5}))
    assert frame.forecast_release.minute == 4
    window, step = candidate.window(frame)
    assert (17 - 5) % step == 0 and all(t.deadline_minute == 17 for t in frame.tasks)
    before = candidate.case.microgrids[0].load_p_mw.copy()
    candidate.window(frame)
    assert all(
        (v == before[k]).all()
        for k, v in candidate.case.microgrids[0].load_p_mw.items()
    )
    assert window.time_hours.size > 0


def test_a1_removes_only_intermediate_progress():
    case, domain, settings = planner_fixture()
    from oilfield_energy.workflows.baseline_study.contracts import DeadlineTask

    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in domain.regions),
        observed=tuple(r.forecasts[0] for r in domain.regions),
        tasks=tuple(
            DeadlineTask(
                task_id=r.region,
                region=r.region,
                direction="up",
                released_minute=0,
                deadline_minute=15,
                required_mw=r.required_reserve_mw,
            )
            for r in domain.regions
        ),
    )
    full, step = HierarchicalCandidate(case, domain, settings).window(frame)
    changed, other_step = HierarchicalCandidate(
        case, domain, settings.model_copy(update={"profile": "A1"})
    ).window(frame)
    assert step == other_step
    differences = 0
    for mg in changed.microgrids:
        a, b = full.storage_reserves[mg.name], changed.storage_reserves[mg.name]
        for key in ("energy_floor_mwh", "energy_ceiling_mwh"):
            for i, (x, y) in enumerate(
                zip(getattr(a, key), getattr(b, key), strict=True)
            ):
                if x != y:
                    differences += 1
                    assert 0 < i * step < 15
        assert (
            replace(
                b,
                energy_floor_mwh=a.energy_floor_mwh,
                energy_ceiling_mwh=a.energy_ceiling_mwh,
            )
            == a
        )
    assert differences > 0


def energy_counterexample():
    study = small_study(1, energy=4.9995)
    r = study.domain.regions[0]
    r = r.model_copy(update={"initial": r.initial.model_copy(update={"p_mw": (-0.2,)})})
    domain = bind_cluster_domain(study.domain.model_copy(update={"regions": (r,)}))
    return study.model_copy(update={"domain": domain}), (
        TubeCommand(p_mw=(0.6,), q_mvar=(0,)),
    )


def test_a2_energy_endpoint_adoption_does_not_weaken_external_object():
    study, command = energy_counterexample()
    frame = initial(study)
    boxes = tuple(point_box(s) for s in frame.states)
    with pytest.raises(ValueError):
        trial_step(study.domain, boxes, command, 0, "full")
    checked = trial_step(study.domain, boxes, command, 0, "A2-E")
    assert checked.endpoints[0].energy_mwh.high < 5
    assert checked.paths[0].energy_mwh.high > 5
    decision = Decision(
        method="P-common",
        minute=0,
        command=command,
        source="economic",
        elapsed_seconds=0,
        library_id="diagnostic",
        options_built=0,
    )
    row = advance_object(study, frame, decision)
    assert row.max_energy_excess_mwh == pytest.approx(0.0002916666667, abs=1e-10)
    assert row.physical_verdict == "failed" and row.after[0].energy_mwh < 5


def test_a2_network_removes_path_box_gate_without_claiming_real_violation():
    study = small_study(1)
    r = study.domain.regions[0]
    resource = r.devices.resources[0].model_copy(update={"q": Interval(low=-2, high=2)})
    r = r.model_copy(
        update={
            "devices": r.devices.model_copy(update={"resources": (resource,)}),
            "initial": r.initial.model_copy(update={"p_mw": (0.8,), "q_mvar": (-0.1,)}),
            "network": r.network.model_copy(update={"pf_min": 0.85}),
        }
    )
    domain = bind_cluster_domain(
        study.domain.model_copy(update={"regions": (r,), "pf_target": 0.85})
    )
    command = (TubeCommand(p_mw=(-0.4,), q_mvar=(-0.7,)),)
    with pytest.raises(ValueError):
        trial_step(domain, (point_box(r.initial),), command, 0, "full")
    check = trial_step(domain, (point_box(r.initial),), command, 0, "A2-N")
    assert check.scope == "A2-N" and check.start_networks and check.networks


@pytest.mark.parametrize("method", ["P-common", "B1-common", "B2-common", "B3-common"])
def test_e5_actual_causal_call_delivery_return_and_busy_rejection(method):
    study = small_study(60)
    offers = service_offers(study.domain, "alternating", 10001, False, 1)
    study = StudyInput.model_validate(
        study.model_copy(update={"tasks": (), "service_requests": offers}).model_dump()
    )
    result = run_study(study, method, select_library, proposal(study))
    assert len(result.service_records) == 2
    first, second = result.service_records
    assert first.accepted and first.complete_delivery and len(first.ticks) == 16
    assert not second.accepted and "active" in second.reason
    assert any(row.before != row.after for row in result.steps[:16])
    assert first.first_full_minute is not None
    assert (
        first.returned_minute is not None
        and first.released_minute == first.returned_minute
    )
    assert replay_study(study, result) == 60
    metrics = evaluate_run(study, result)
    assert metrics.external_offers == 2 and metrics.completely_delivered_offers == 1
    changed = first.model_copy(update={"complete_delivery": False})
    with pytest.raises(ValueError, match="complete service"):
        replay_study(
            study, result.model_copy(update={"service_records": (changed, second)})
        )


@pytest.mark.parametrize("profile", ["A2-E", "A2-N", "A2-EN"])
def test_ablated_call_and_return_keep_explicit_scope_and_replay(profile):
    study = small_study(17)
    study = StudyInput.model_validate(
        study.model_copy(
            update={
                "tasks": (),
                "settings": study.settings.model_copy(update={"profile": profile}),
                "service_requests": service_offers(study.domain, "positive", 1, False),
            }
        ).model_dump()
    )
    result = run_study(study, "P-common", select_library, proposal(study))
    record = result.service_records[0]
    assert (
        record.accepted
        and record.complete_delivery
        and record.return_path.scope == profile
    )
    assert all(s.scope == profile for s in record.return_path.steps)
    assert replay_study(study, result) == 17


def test_decision_outage_retains_own_path_without_freezing_object():
    study = small_study(2)
    study = study.model_copy(
        update={
            "faults": (
                ExperimentFault(kind="decision_timeout", start_minute=0, end_minute=2),
            )
        }
    )
    for method in ("P-common", "B1-common", "B2-common", "B3-common"):
        result = run_study(study, method, select_library, proposal(study))
        assert result.initial_path is not None
        assert all(r.decision.source in ("backup", "terminal") for r in result.steps)
        assert all(
            "injected decision timeout" in r.decision.reason for r in result.steps
        )
        assert replay_study(study, result) == 2


@pytest.mark.parametrize(
    "family", ["positive", "negative", "reversal", "alternating", "random_walk"]
)
def test_request_families_obey_frozen_slew_and_are_causal(family):
    from oilfield_energy.workflows.baseline_study.services import (
        service_admission,
        service_command,
    )

    study = small_study(16)
    delivery = study.domain.delivery_policy.model_copy(
        update={"activation_slew_fraction_per_minute": 0.5}
    )
    domain = bind_cluster_domain(
        study.domain.model_copy(update={"delivery_policy": delivery})
    )
    offers = service_offers(domain, family, 10001, False)
    study = StudyInput.model_validate(
        study.model_copy(
            update={"domain": domain, "tasks": (), "service_requests": offers}
        ).model_dump()
    )
    seq = offers[0].requests_mw
    r = domain.regions[0].required_reserve_mw
    assert all(
        abs(a[0] - b[0]) <= 0.5 * r + 1e-12
        for a, b in zip(seq, ((0,),) + seq[:-1], strict=True)
    )
    if family == "alternating":
        assert [x[0] / r for x in seq[:8]] == pytest.approx(
            [0, 0.5, 1, 0.5, 0, -0.5, -1, -0.5]
        )
    frame = initial(study)
    admitted = service_admission(study, frame, "P-common")
    # No future request array is in the controller's service-command arguments.
    command, tick = service_command(study, frame, admitted, seq[0])
    alternative = service_offers(domain, "negative", 9, False)[0].model_copy(
        update={"requests_mw": (seq[0],) * 16}
    )
    changed = study.model_copy(update={"service_requests": (alternative,)})
    assert service_command(changed, frame, admitted, seq[0]) == (command, tick)


def test_candidate_only_outage_keeps_the_methods_distinct():
    from oilfield_energy.workflows.baseline_study.api import LibraryController

    study = small_study(1)
    frame = initial(study)
    for method in ("P-common", "B1-common", "B2-common", "B3-common"):
        controller = LibraryController(study, method, select_library, proposal(study))
        controller.initialize(frame)
        decision = controller.decide(frame, candidate_available=False)
        assert decision.candidate.commands is None
        assert (
            decision.source in ("backup", "terminal")
            if method in ("P-common", "B2-common")
            else decision.source == "economic"
        )


def test_adverse_candidate_is_currently_physical_and_is_compared_in_one_state():
    from oilfield_energy.workflows.baseline_study.api import adverse_proposal
    from oilfield_energy.workflows.cluster_execution.api import (
        certify_cluster_physical_step,
    )

    study = small_study(1, energy=0.52)
    frame = initial(study)
    candidate = adverse_proposal(study, frame, 30)
    assert candidate.commands is not None
    certify_cluster_physical_step(
        study.domain, tuple(point_box(s) for s in frame.states), candidate.commands, 0
    )
    report = verify_common_strength(study, frame, candidate, select_library, seconds=30)
    assert all(c.verdict == "passed" for c in report.checks)
    # Empty full-deadline family is a diagnostic, not B3 strength acceptance.
    assert not report.accepted
    p, _, b2, _ = report.checks
    assert p.decision.source != "economic"
    assert b2.decision.command is not None
    # Unproven future recovery is not a claim that physical failure is inevitable.
    assert "unproven" in candidate.reason
