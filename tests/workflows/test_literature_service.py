"""L1 common-object adaptation: aggregate allocation, causality and exact return."""

import pytest
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain
from oilfield_energy.workflows.literature_service.api import run_dlr_ac, replay_dlr_ac
from oilfield_energy.workflows.literature_service.contracts import DLRACRequest
from tests.support.literature_service import dedicated_study
from tests.support.baseline_study import small_study


def request(trace=(0.8, 0.8), minutes=10):
    return DLRACRequest(
        discharge_requests_mw=trace,
        reserved_mwh=0.1,
        recovery_minutes=minutes - len(trace),
        scales=(1, 0),
        svg_shifts_mvar=(0,),
        projection_budget_seconds=30,
    )


def test_dynamic_cluster_allocation_and_actual_energy_return():
    result = run_dlr_ac(dedicated_study(asymmetric=True), request())
    first = result.steps[0]
    assert first.reference_storage_mw == pytest.approx((0.4, 0.4))
    assert first.physical.after[0].p_mw[0] == pytest.approx(0)
    assert first.physical.after[1].p_mw[0] == pytest.approx(0.8)
    assert result.complete_endpoint_tracking
    # Linear response has a first-minute ramp; endpoint success is not whole-call delivery.
    assert not result.complete_sampled_tracking
    assert first.maximum_sampled_tracking_error_mw == pytest.approx(0.8)
    assert first.delivered_energy_mwh == pytest.approx(0.8 / 120)
    assert first.pcc_delivery_minus_storage_mw == pytest.approx(0)
    assert first.storage_reference_correction_mw == pytest.approx((-0.4, 0.4))
    assert result.physical_certified
    assert result.returned_at_end
    assert result.steps[-1].initial_energy_error_mwh == pytest.approx((0, 0), abs=1e-7)
    assert not result.original_dlr_guarantee
    assert len(result.steps) == 10


def test_future_requests_do_not_change_earlier_decision():
    study = dedicated_study()
    left = run_dlr_ac(study, request((0.8, 0.2)))
    right = run_dlr_ac(study, request((0.8, 1.2)))
    assert left.steps[0].command == right.steps[0].command
    assert left.packet == right.packet
    assert left.steps[0].physical == right.steps[0].physical


def test_unproven_candidates_continue_physics_and_keep_failure():
    study = dedicated_study()
    region = study.domain.regions[0]
    domain = study.domain.model_copy(
        update={
            "regions": (
                region.model_copy(
                    update={
                        "network": region.network.model_copy(
                            update={"voltage_min_pu": 1.01}
                        )
                    }
                ),
                study.domain.regions[1],
            )
        }
    )
    result = run_dlr_ac(
        study.model_copy(update={"domain": bind_cluster_domain(domain)}), request()
    )
    assert len(result.steps) == 10
    assert all(s.selected_index is None for s in result.steps)
    assert not result.physical_certified
    assert not result.complete_endpoint_tracking
    assert all(s.attempts and any(a.reason for a in s.attempts) for s in result.steps)


def test_reject_ambiguous_goal_and_incomplete_horizon():
    with pytest.raises(ValueError, match="dedicated"):
        run_dlr_ac(small_study(10), request())
    with pytest.raises(ValueError, match="exactly"):
        run_dlr_ac(dedicated_study(), request(minutes=11))
    with pytest.raises(ValueError, match="nonnegative"):
        request((-0.8,))


def test_replay_rejects_changed_allocation_baseline_and_return_claim():
    study = dedicated_study()
    result = run_dlr_ac(study, request())
    assert replay_dlr_ac(study, result) == 10
    for changed in (
        result.model_copy(update={"target_energy_mwh": (1, 1)}),
        result.model_copy(update={"complete_sampled_tracking": True}),
        result.model_copy(
            update={
                "steps": (result.steps[0].model_copy(update={"selected_index": None}),)
                + result.steps[1:]
            }
        ),
    ):
        with pytest.raises(ValueError, match="differs"):
            replay_dlr_ac(study, changed)


def test_count_exhaustion_is_not_infeasibility_and_can_be_replayed():
    study = dedicated_study(asymmetric=True)
    result = run_dlr_ac(study, request().model_copy(update={"max_candidates": 1}))
    assert result.steps[0].exhausted
    assert result.steps[0].selected_index is None
    assert not result.complete_endpoint_tracking
    assert replay_dlr_ac(study, result) == 10
