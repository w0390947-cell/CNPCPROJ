"""Independent numerical feedback, causal delay and replay integrity."""

import pytest

from oilfield_energy.bootstrap.adapters.baseline_optimizer import select_library
from oilfield_energy.modules.resources.contracts import ValidationObjectSettings
from oilfield_energy.workflows.baseline_study.api import (
    IndependentObject,
    run_study,
    replay_study,
    paper_run_metrics,
    paired_paper_metrics,
    verify_object_refinement,
)
from oilfield_energy.workflows.baseline_study.contracts import CandidateProposal
from tests.support.baseline_study import small_study


@pytest.mark.parametrize("model", ["independent-linear-v1", "continuous-zoh-rk4-v1"])
def test_independent_feedback_replays_and_does_not_claim_interval_safety(model):
    study = small_study().model_copy(update={"tasks": ()})
    settings = ValidationObjectSettings(
        model=model, command_delay_seconds=0 if model == "independent-linear-v1" else 3
    )
    frames = []

    def candidate(frame, seconds):
        frames.append(frame)
        return CandidateProposal(commands=study.prefixes[1][0], source="fixture")

    result = run_study(
        study,
        "P-common",
        select_library,
        candidate,
        object_executor=IndependentObject(settings),
    )
    assert result.steps[1].before == result.steps[0].after
    assert frames[1].states == result.steps[0].after
    assert result.steps[0].after[0].p_mw[0] < 0
    assert result.steps[0].after[0].energy_mwh > result.steps[0].before[0].energy_mwh
    assert all(
        r.physical_verdict == "unknown" and not r.violations for r in result.steps
    )
    assert result.total_cost_cny is not None
    assert replay_study(study, result, object_executor=IndependentObject(settings)) == 2
    with pytest.raises(ValueError, match="trajectory or accounting"):
        replay_study(study, result)
    assert not paper_run_metrics(
        study, result, inventory_value_cny_per_stored_mwh=280
    ).service_and_safety_success


def test_paired_metrics_keep_failure_costs_and_explicitly_count_missing_pairs():
    study = small_study()
    result = run_study(
        study,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(
            commands=study.terminal, source="fixture"
        ),
    )
    metric = paper_run_metrics(study, result, inventory_value_cny_per_stored_mwh=280)
    failed = metric.model_copy(
        update={
            "method": "B1-common",
            "service_and_safety_success": False,
            "inventory_adjusted_bill_cny": metric.inventory_adjusted_bill_cny + 10,
        }
    )
    missing = failed.model_copy(
        update={
            "seed": 10002,
            "inventory_adjusted_bill_cny": None,
            "complete_bill_cny": None,
        }
    )
    report = paired_paper_metrics(
        (metric, metric.model_copy(update={"seed": 10002})),
        (failed, missing),
        seed=4,
        draws=100,
    )
    assert report.paired_runs == 2 and report.right_unsuccessful == 2
    assert report.both_complete_costs == report.missing_cost_pairs == 1
    assert report.cost_difference_mean_cny == pytest.approx(-10)
    assert report.cost_difference_ci95_cny == pytest.approx((-10, -10))
    with pytest.raises(ValueError, match="pseudoreplication"):
        paired_paper_metrics((metric, metric), (failed, failed), seed=4)
    with pytest.raises(ValueError, match="repeated seeds across cases"):
        paired_paper_metrics(
            (metric, metric.model_copy(update={"run_id": "another-case"})),
            (failed, failed.model_copy(update={"run_id": "another-case"})),
            seed=4,
        )
    with pytest.raises(ValueError, match="100 bootstrap draws"):
        paired_paper_metrics((missing,), (missing,), seed=4, draws=0)
    with pytest.raises(ValueError, match="inputs/valuation"):
        paired_paper_metrics(
            (metric,),
            (failed.model_copy(update={"input_sha256": "different"}),),
            seed=4,
        )


def test_independent_refinement_freezes_commands_and_reports_convergence_without_proof():
    study = small_study().model_copy(update={"tasks": ()})
    result = run_study(
        study,
        "P-common",
        select_library,
        lambda frame, seconds: CandidateProposal(
            commands=study.prefixes[1][0], source="fixture"
        ),
    )
    settings = ValidationObjectSettings(
        model="continuous-zoh-rk4-v1",
        command_delay_seconds=5,
        time_constant_multiplier=1.2,
    )
    report = verify_object_refinement(study, result, settings)
    assert report.converged and not report.safety_certified
    assert report.integration_seconds == (1, 0.5, 0.1)
    assert report.sampled_violating_minutes == (0, 0, 0)
    assert len(report.comparisons) == 2
    assert all(c.maximum_energy_error_mwh < 1e-10 for c in report.comparisons)
    with pytest.raises(ValueError, match="matching input identity"):
        verify_object_refinement(
            study.model_copy(update={"seed": 10002}), result, settings
        )
    with pytest.raises(ValueError, match="strictly decreasing"):
        verify_object_refinement(study, result, settings, integration_seconds=(0.1, 1))


@pytest.mark.parametrize(
    "model,withdrawn",
    [("independent-linear-v1", False), ("continuous-zoh-rk4-v1", True)],
)
def test_observed_domain_exit_latches_common_emergency_before_new_optimization(
    model, withdrawn
):
    study = small_study().model_copy(update={"tasks": ()})
    settings = ValidationObjectSettings(
        model=model, command_delay_seconds=5 if withdrawn else 0
    )
    called = []

    def candidate(frame, seconds):
        called.append(frame.minute)
        return CandidateProposal(commands=study.prefixes[1][0], source="fixture")

    result = run_study(
        study,
        "P-common",
        select_library,
        candidate,
        object_executor=IndependentObject(settings),
        withdraw_on_domain_exit=True,
    )
    assert (result.steps[1].decision.source == "emergency") == withdrawn
    assert called == ([0] if withdrawn else [0, 1])
    assert (
        replay_study(
            study,
            result,
            object_executor=IndependentObject(settings),
            withdraw_on_domain_exit=True,
        )
        == 2
    )
    with pytest.raises(ValueError, match="withdrawal policy differs"):
        replay_study(study, result, object_executor=IndependentObject(settings))
    if withdrawn:
        assert "observed-domain-exit at minute 1" in result.steps[1].decision.reason
        assert result.steps[1].service_withdrawn
