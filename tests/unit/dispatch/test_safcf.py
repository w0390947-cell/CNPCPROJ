"""Literal soft-bound degeneracy and separately labelled SAFCF adaptation."""

import pytest
from oilfield_energy.modules.dispatch.api import safcf_scalar_decision
from oilfield_energy.modules.dispatch.contracts import SAFCFDecisionInput
from oilfield_energy.modules.dispatch.contracts import (
    FutureCostCut,
    PiecewiseFutureCost,
)
from oilfield_energy.modules.dispatch.api import (
    original_soft_bounds,
    reachable_soft_bounds,
    observed_scenario_weights,
    synthesized_future_cost,
    online_future_cuts,
    train_safcf_recourse,
)
from oilfield_energy.modules.dispatch.contracts import StorageRecourse
from oilfield_energy.modules.dispatch.adapters.safcf_recourse import (
    ConvexStorageRecourse,
)


def test_original_recurrence_degenerates_and_infeasibility_is_not_clipped_away():
    bounds = original_soft_bounds(0, 5, 2, (0.1, -0.1, 0.2))
    assert bounds.lower_mwh == bounds.upper_mwh
    assert bounds.lower_mwh == pytest.approx((1.8, 1.9, 1.8, 2))
    assert bounds.degenerate_nodes == (0, 1, 2, 3)
    invalid = original_soft_bounds(0, 5, 0.1, (1,))
    assert invalid.infeasible_nodes == (0,)
    assert invalid.lower_mwh[0] > invalid.upper_mwh[0]


def test_explicit_repair_uses_a_reachable_energy_band_and_retains_terminal_target():
    bounds = reachable_soft_bounds(0, 5, 2, ((-0.2, 0.1),) * 3)
    assert bounds.model == "reachable-terminal-band-adapted-v1"
    assert bounds.lower_mwh == pytest.approx((1.7, 1.8, 1.9, 2))
    assert bounds.upper_mwh == pytest.approx((2.6, 2.4, 2.2, 2))
    assert bounds.degenerate_nodes == (3,)


def recourse(price):
    return StorageRecourse(
        prices_cny_per_mwh=(price,),
        lower_energy_mwh=(0, 1),
        upper_energy_mwh=(2, 1),
        charge_limit_mw=2,
        discharge_limit_mw=2,
        eta_charge=1,
        eta_discharge=1,
        step_hours=1,
    )


def test_online_dual_cuts_offline_training_and_synthesis_have_analytic_values():
    oracle = ConvexStorageRecourse()
    grid = (0.0, 1.0, 2.0)
    cuts = online_future_cuts(recourse(100), grid, oracle)
    training = train_safcf_recourse(
        ((20001, recourse(200)), (20002, recourse(400))), grid, oracle
    )
    # One-period recourse is price * (1 - energy); mean training price is 300.
    assert training.future_cost.costs_cny == pytest.approx((300, 0, -300), abs=1e-6)
    value = synthesized_future_cost(0.5, cuts, training.future_cost, 0.25)
    assert value == pytest.approx(75, abs=1e-6)
    assert training.training_estimates == 6
    with pytest.raises(ValueError, match="training seeds"):
        train_safcf_recourse(((10001, recourse(200)),), grid, oracle)


def test_scenario_update_uses_distances_and_is_stable_for_large_errors():
    weights = observed_scenario_weights((0.0,), ((10000.0,), (10001.0,)), 0.001)
    assert sum(weights) == pytest.approx(1) and weights[0] == 1
    assert observed_scenario_weights((2, 3), ((2, 3), (2, 3)), 1) == (0.5, 0.5)


def decision_request():
    return SAFCFDecisionInput(
        energy_mwh=1,
        next_lower_mwh=0,
        next_upper_mwh=2,
        charge_limit_mw=1,
        discharge_limit_mw=1,
        eta_charge=1,
        eta_discharge=1,
        step_hours=1,
        observed_price_cny_per_mwh=100,
        online_cuts=(FutureCostCut(intercept_cny=600, slope_cny_per_mwh=-300),),
        offline=PiecewiseFutureCost(knots_mwh=(0, 1, 2), costs_cny=(0, 200, 400)),
        offline_weight=0.3,
    )


def test_scalar_synthesis_ablations_act_on_decisions_and_original_point_removes_freedom():
    request = decision_request()
    online = safcf_scalar_decision(request.model_copy(update={"offline_weight": 0}))
    offline = safcf_scalar_decision(request.model_copy(update={"offline_weight": 1}))
    assert online.next_energy_mwh == 2 and offline.next_energy_mwh == 0
    assert safcf_scalar_decision(request).next_energy_mwh == 2
    for weight in (0, 0.3, 1):
        fixed = safcf_scalar_decision(
            request.model_copy(
                update={
                    "next_lower_mwh": 1.5,
                    "next_upper_mwh": 1.5,
                    "offline_weight": weight,
                }
            )
        )
        assert fixed.next_energy_mwh == 1.5 and fixed.storage_output_mw == -0.5
    impossible = safcf_scalar_decision(
        request.model_copy(update={"next_lower_mwh": 3, "next_upper_mwh": 3})
    )
    assert impossible.status == "infeasible" and impossible.next_energy_mwh is None


def test_scalar_dispatch_checks_online_kinks_not_only_grid_knots():
    request = decision_request().model_copy(
        update={
            "offline_weight": 0,
            "observed_price_cny_per_mwh": 0,
            "online_cuts": (
                FutureCostCut(intercept_cny=0.3, slope_cny_per_mwh=-1),
                FutureCostCut(intercept_cny=-0.3, slope_cny_per_mwh=1),
            ),
        }
    )
    result = safcf_scalar_decision(request)
    assert result.next_energy_mwh == pytest.approx(0.3)
    assert result.objective_cny == pytest.approx(0)
