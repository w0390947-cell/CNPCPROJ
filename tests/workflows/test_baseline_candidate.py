"""Causal candidate integration and shared finite-library fairness."""

from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest

from oilfield_energy.bootstrap.adapters.baseline_planner import HierarchicalCandidate
from oilfield_energy.bootstrap.adapters.baseline_planner import candidate_for_study
from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.baseline_study.api import (
    LibraryController,
    held_disturbances,
    run_study,
    replay_study,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    DeadlineTask,
    Frame,
    StudyInput,
)
from tests.support.baseline_study import small_study
from tests.support.baseline_planner import planner_fixture
from tests.support.cluster_safety import observed


def test_failed_coordination_without_regional_plans_is_an_unavailable_proposal(
    monkeypatch,
):
    from oilfield_energy.bootstrap.adapters import baseline_planner
    from oilfield_energy.workflows.cluster_execution.contracts import (
        CoordinationRecoveryReport,
        CoordinationRecoveryRound,
    )

    case, domain, settings = planner_fixture()
    report = CoordinationRecoveryReport(
        accepted=False,
        stop_reason="coordination_failed",
        reason="ADMM did not converge",
        rounds=(
            CoordinationRecoveryRound(
                round=1, outcome="coordination_failed", admm_iterations=8
            ),
        ),
    )
    monkeypatch.setattr(
        baseline_planner,
        "solve_with_reference_recovery",
        lambda **kwargs: SimpleNamespace(
            report=report, payload=SimpleNamespace(plans={})
        ),
    )
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in domain.regions),
        tasks=(),
        observed=observed(domain),
    )
    proposal = HierarchicalCandidate(case, domain, settings)(frame, 90)
    assert proposal.commands is None and proposal.plans == ()
    assert proposal.recovery == report and proposal.admm_iterations == 8
    assert report.reason in proposal.reason
    assert all(r.region in proposal.reason for r in domain.regions)


def test_current_state_and_original_off_grid_deadline_enter_real_planning_window():
    case, domain, settings = planner_fixture()
    settings = settings.model_copy(
        update={
            "planning_minutes": 5,
            "policy": settings.policy.model_copy(update={"horizon_minutes": 20}),
        }
    )
    planner = HierarchicalCandidate(case, domain, settings)
    states = tuple(
        r.initial.model_copy(update={"energy_mwh": 1.8}) for r in domain.regions
    )
    task = DeadlineTask(
        task_id="original",
        region=domain.regions[0].region,
        direction="up",
        released_minute=0,
        deadline_minute=17,
        required_mw=0.05,
    )
    frame = Frame(minute=5, states=states, tasks=(task,), observed=observed(domain, 5))
    window, step = planner.window(frame)
    assert step == 1 and 17 in tuple(round(x * 60) for x in window.time_hours)
    assert all(m.storage.e_initial_mwh == 1.8 for m in window.microgrids)
    assert all(
        v.start_minute == 5 and v.initial_power_mw == 0
        for v in window.storage_reachability.values()
    )
    assert task.deadline_minute == 17
    with pytest.raises(ValueError, match="physical domain"):
        HierarchicalCandidate(
            replace(case, cluster_import_limit_mw=999), domain, settings
        )


def test_all_methods_receive_candidate_enrichment_with_same_information_and_budget():
    study = small_study(1)
    target = (TubeCommand(p_mw=(-0.1,), q_mvar=(0,)),)
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )
    calls = []

    def proposal(current, seconds):
        calls.append((current, seconds))
        return CandidateProposal(
            commands=target,
            source="controlled",
            frame_sha256=sha256(current.model_dump_json().encode()).hexdigest(),
        )

    decisions = [
        LibraryController(study, m, select_library, proposal).decide(frame)
        for m in ("P-common", "B1-common", "B2-common", "B3-common")
    ]
    assert len(calls) == 4 and all(f == frame and 0 < s <= 30 for f, s in calls)
    assert len({d.library_id for d in decisions}) == 1
    assert decisions[0].options_built == 1
    assert all(d.options_built == 3 for d in decisions[1:])
    assert decisions[0].command == decisions[2].command == target


def test_candidate_failure_and_wrong_state_never_destroy_saved_continuation():
    study = small_study(1)
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )
    c = LibraryController(
        study,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(
            commands=study.terminal, source="stale", frame_sha256="wrong"
        ),
    )
    c.initialize(frame)
    saved = c.retained
    d = c.decide(frame)
    assert d.source in ("backup", "terminal") and d.path == saved
    assert "different observed state" in d.reason


def test_zero_solar_cap_and_version_boundary_are_not_silently_changed():
    _, domain, _ = planner_fixture()
    upper = tuple(
        tuple(
            tuple(
                0.0 if x.kind == "pv" else max(f.available_mw[i], x.p.high)
                for i, x in enumerate(r.devices.resources)
            )
            for r, f in zip(domain.regions, observed(domain), strict=True)
        )
        for _ in range(1)
    )
    result = held_disturbances(domain, 1, seed=1, family=1, availability_upper=upper)
    assert all(
        f.available_mw[i] == 0
        for r, f in zip(domain.regions, result[0], strict=True)
        for i, x in enumerate(r.devices.resources)
        if x.kind == "pv"
    )
    invalid = tuple(
        tuple(
            tuple(
                -0.1 if x.kind == "pv" else value
                for x, value in zip(r.devices.resources, caps, strict=True)
            )
            for r, caps in zip(domain.regions, row, strict=True)
        )
        for row in upper
    )
    with pytest.raises(ValueError, match="upper bound"):
        held_disturbances(domain, 1, seed=1, family=1, availability_upper=invalid)
    study = small_study(1)
    old = study.model_copy(
        update={
            "settings": study.settings.model_copy(
                update={"version": "deadline-full-call-study-v1"}
            )
        }
    )
    with pytest.raises(ValueError, match="archived"):
        run_study(
            old,
            "P-common",
            select_library,
            lambda f, s: CandidateProposal(commands=None, source="test"),
        )


@pytest.mark.parametrize("minute_tracking", [False, True])
def test_real_hierarchical_candidate_runs_without_old_controller_admission(
    monkeypatch, minute_tracking
):
    from oilfield_energy.workflows.cluster_execution.api import (
        ClusterSafetyController,
        construct_cluster_initial_continuation,
    )

    case, domain, settings = planner_fixture()
    settings = settings.model_copy(
        update={"minute_reference_tracking": minute_tracking}
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("old supervisor must not filter the candidate")

    monkeypatch.setattr(ClusterSafetyController, "certify_candidate", forbidden)
    planner = HierarchicalCandidate(case, domain, settings)
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in domain.regions),
        tasks=(),
        observed=observed(domain),
    )
    result = planner(frame, 90)
    assert result.commands is not None, result.reason
    assert result.recovery is not None and result.recovery.accepted
    assert len(result.plans) == 3 and result.configuration_sha256
    assert result.frame_sha256 == sha256(frame.model_dump_json().encode()).hexdigest()
    terminal, _, _ = construct_cluster_initial_continuation(
        domain, enforce_legacy_reserve_gate=False
    )
    defaults = small_study(1)
    study = StudyInput(
        run_id="solver-loop",
        seed=10001,
        domain=domain,
        terminal=terminal,
        prefixes=((),),
        observations=(frame.observed,) * (2 if minute_tracking else 1),
        tasks=(),
        prices_cny_per_mwh=(float(case.price_cny_per_mwh[0]),)
        * (2 if minute_tracking else 1),
        forecast_prices_cny_per_mwh=tuple(
            float(case.price_cny_per_mwh[min(k // 15, len(case.time_hours) - 1)])
            for k in range(len(domain.regions[0].forecasts))
        ),
        candidate_source="hierarchical-minute-reference-v1"
        if minute_tracking
        else "hierarchical-admm-strict-ac-v1",
        candidate_configuration_sha256=planner.configuration_sha256,
        settings=defaults.settings.model_copy(
            update={
                "horizon_minutes": 5,
                "planning_interval_minutes": 1 if minute_tracking else 5,
                "decision_budget_seconds": 90,
            }
        ),
    )
    bound = candidate_for_study(case, settings, study)
    actual = run_study(study, "B3-common", select_library, bound)
    assert actual.steps[0].decision.candidate is not None
    assert replay_study(study, actual) == (2 if minute_tracking else 1)
    if minute_tracking:
        tracked = actual.steps[1].decision.candidate
        assert (
            tracked is not None and tracked.source == "hierarchical-minute-reference-v1"
        )
        assert tracked.commands is not None
        assert tracked.plans == actual.steps[0].decision.candidate.plans
        assert tracked.frame_sha256 != actual.steps[0].decision.candidate.frame_sha256
    with pytest.raises(ValueError, match="forecast prices"):
        candidate_for_study(
            case,
            settings,
            study.model_copy(update={"forecast_prices_cny_per_mwh": (1.0,)}),
        )
    with pytest.raises(ValueError, match="cost coefficients"):
        candidate_for_study(
            case,
            settings,
            study.model_copy(
                update={
                    "settings": study.settings.model_copy(
                        update={"throughput_cny_per_mwh": 999.0}
                    )
                }
            ),
        )
