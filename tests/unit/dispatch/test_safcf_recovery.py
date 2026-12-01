"""Literal point-band degeneracy, explicit repair and causal training/validation."""

import pytest
from oilfield_energy.modules.dispatch.api import (
    train_safcf_recovery,
    run_safcf_recovery,
    validate_safcf_weight,
)
from oilfield_energy.modules.dispatch.contracts import (
    SAFCFRecoveryModel,
    SAFCFRecoverySettings,
    SAFCFPriceScenario,
    SAFCFPriceForecastSettings,
)
from oilfield_energy.modules.dispatch.adapters.safcf_recourse import (
    ConvexStorageRecourse,
)
from oilfield_energy.bootstrap.adapters.safcf_prices import AutoregressivePrices


@pytest.fixture
def trained():
    physical = SAFCFRecoveryModel(
        energy_min_mwh=0,
        energy_max_mwh=4,
        terminal_energy_mwh=2,
        charge_limit_mw=1,
        discharge_limit_mw=1,
        eta_charge=1,
        eta_discharge=1,
        step_hours=1,
        planned_increments_mwh=(0, 0, 0),
    )
    samples = tuple(
        SAFCFPriceScenario(seed=seed, prices_cny_per_mwh=prices)
        for seed, prices in ((20001, (10, 50, 80)), (20002, (20, 60, 90)))
    )
    return train_safcf_recovery(
        physical, samples, ConvexStorageRecourse(), grid_points=5
    )


def test_literal_soft_bounds_force_same_recovery_for_all_weights(trained):
    actual = SAFCFPriceScenario(seed=10001, prices_cny_per_mwh=(10, 50, 80))
    forecaster = AutoregressivePrices(SAFCFPriceForecastSettings())
    results = [
        run_safcf_recovery(
            trained,
            actual,
            1.5,
            (20, 30, 40),
            SAFCFRecoverySettings(
                band="original-point",
                offline_weight=w,
                scenario_count=2,
                online_grid_points=3,
            ),
            ConvexStorageRecourse(),
            forecaster,
        )
        for w in (0, 0.5, 1)
    ]
    assert all(r.complete for r in results)
    assert all(r.bounds.degenerate_nodes == (0, 1, 2, 3) for r in results)
    assert all(
        tuple(s.energy_after_mwh for s in r.steps) == pytest.approx((2, 2, 2))
        for r in results
    )
    assert all(r.total_cost_cny == pytest.approx(5) for r in results)
    assert all(not r.original_network_reproduction for r in results)


def test_repaired_recovery_is_causal_and_returns_to_original_target(trained):
    seen = []
    base = AutoregressivePrices(SAFCFPriceForecastSettings())

    def forecast(history, horizon, count, seed):
        seen.append(history)
        return base(history, horizon, count, seed)

    settings = SAFCFRecoverySettings(
        band="reachable-adapted", scenario_count=2, online_grid_points=3
    )
    a = run_safcf_recovery(
        trained,
        SAFCFPriceScenario(seed=10001, prices_cny_per_mwh=(10, 50, 80)),
        1.5,
        (20, 30, 40),
        settings,
        ConvexStorageRecourse(),
        forecast,
    )
    b = run_safcf_recovery(
        trained,
        SAFCFPriceScenario(seed=10001, prices_cny_per_mwh=(10, 500, 800)),
        1.5,
        (20, 30, 40),
        settings,
        ConvexStorageRecourse(),
        forecast,
    )
    assert seen == [(20, 30, 40, 10), (20, 30, 40, 10)]
    assert a.steps[0] == b.steps[0]
    assert a.complete and b.complete
    assert a.terminal_error_mwh < 1e-8
    assert a.bounds.lower_mwh[1] < a.bounds.upper_mwh[1]


def test_validation_keeps_all_weights_and_rejects_test_seeds(trained):
    settings = SAFCFRecoverySettings(
        band="original-point", scenario_count=1, online_grid_points=2
    )
    oracle = ConvexStorageRecourse()
    forecast = AutoregressivePrices(SAFCFPriceForecastSettings())
    validation = (SAFCFPriceScenario(seed=1001, prices_cny_per_mwh=(10, 50, 80)),)
    result = validate_safcf_weight(
        trained, validation, 1.5, (20, 30, 40), settings, (0, 1), oracle, forecast
    )
    assert len(result.scores) == 2 and result.selected_weight == 0
    assert all(s.failed_runs == 0 for s in result.scores)
    with pytest.raises(ValueError, match="validation seeds"):
        validate_safcf_weight(
            trained,
            (validation[0].model_copy(update={"seed": 10001}),),
            1.5,
            (20, 30, 40),
            settings,
            (0, 1),
            oracle,
            forecast,
        )


def test_literal_unreachable_next_point_is_recorded_not_clipped(trained):
    result = run_safcf_recovery(
        trained,
        SAFCFPriceScenario(seed=10001, prices_cny_per_mwh=(10, 50, 80)),
        0,
        (20, 30, 40),
        SAFCFRecoverySettings(band="original-point", policy="myopic"),
        ConvexStorageRecourse(),
        AutoregressivePrices(SAFCFPriceForecastSettings()),
    )
    assert not result.complete
    assert all(
        s.status == "infeasible" and s.energy_after_mwh == 0 for s in result.steps
    )
    assert result.terminal_error_mwh == 2


def test_mpc_reference_matches_hand_computed_ideal_storage_arbitrage(trained):
    # Frozen perfect forecast is an analytic oracle case, not forecast performance.
    def forecast(history, horizon, count, seed):
        return ((50, 80),) * count

    result = run_safcf_recovery(
        trained,
        SAFCFPriceScenario(seed=10001, prices_cny_per_mwh=(10, 50, 80)),
        1.5,
        (20, 30, 40),
        SAFCFRecoverySettings(band="reachable-adapted", policy="mpc", scenario_count=1),
        ConvexStorageRecourse(),
        forecast,
    )
    assert result.complete
    assert result.total_cost_cny == pytest.approx(-45, abs=1e-6)
    assert tuple(s.energy_after_mwh for s in result.steps) == pytest.approx(
        (2.5, 3, 2), abs=1e-7
    )


def test_offline_and_myopic_do_not_call_forecaster(trained):
    def forbidden(*args):
        raise AssertionError("offline ablation must not use online forecast")

    for policy in ("offline-only", "myopic"):
        result = run_safcf_recovery(
            trained,
            SAFCFPriceScenario(seed=10001, prices_cny_per_mwh=(10, 50, 80)),
            1.5,
            (20, 30, 40),
            SAFCFRecoverySettings(band="reachable-adapted", policy=policy),
            ConvexStorageRecourse(),
            forbidden,
        )
        assert result.complete


def test_weighted_online_value_is_sum_of_maxima_at_distinct_kinks():
    from oilfield_energy.modules.dispatch.application_safcf_recovery import (
        _weighted_cuts,
    )
    from oilfield_energy.modules.dispatch.contracts import FutureCostCut

    groups = (
        (
            FutureCostCut(intercept_cny=0, slope_cny_per_mwh=0),
            FutureCostCut(intercept_cny=-2, slope_cny_per_mwh=1),
        ),
        (
            FutureCostCut(intercept_cny=1, slope_cny_per_mwh=-1),
            FutureCostCut(intercept_cny=0, slope_cny_per_mwh=0),
        ),
    )
    cuts = _weighted_cuts(groups, (0.5, 0.5), 0, 3)
    for energy, expected in ((0, 0.5), (1, 0), (1.5, 0), (2, 0), (3, 0.5)):
        assert max(
            c.intercept_cny + c.slope_cny_per_mwh * energy for c in cuts
        ) == pytest.approx(expected)
