"""E0 L2 diagnostics, NOT a reproduction of Hu's trajectory training.

Hand reference: one remaining ideal-storage step costs c * (2 - E).
Historical mean c=20 and declared online c=80 give opposite first actions
at observed c=50. The original-point interpretation removes that freedom.
Evidence JSON retains every paired run, including the unreachable case.
See docs/modeling/L2_E0_Mechanism_Verification.md for the acceptance boundary.
"""

import json
from pathlib import Path

import pytest

from oilfield_energy.modules.dispatch.api import (
    observed_scenario_weights,
    run_safcf_recovery,
    train_safcf_recovery,
)
from oilfield_energy.modules.dispatch.contracts import (
    SAFCFPriceScenario,
    SAFCFRecoverySettings,
    SAFCFTrainingRequest,
)
from oilfield_energy.modules.dispatch.adapters.safcf_recourse import (
    ConvexStorageRecourse,
)


@pytest.fixture
def training_input():
    path = (
        Path(__file__).resolve().parents[2]
        / "configs/experiments/e0/l2-minimal-training.json"
    )
    return SAFCFTrainingRequest.model_validate_json(path.read_text(encoding="utf-8"))


def save_evidence(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )


def test_grid_training_has_analytic_values_and_is_not_trajectory_training(
    training_input, tmp_path
):
    calls = []
    oracle = ConvexStorageRecourse()

    def traced(request, energy):
        estimate = oracle(request, energy)
        calls.append(
            {
                "request": request.model_dump(mode="json"),
                "result": estimate.model_dump(mode="json"),
            }
        )
        return estimate

    result = train_safcf_recovery(
        training_input.physical,
        training_input.samples,
        traced,
        grid_points=training_input.grid_points,
    )
    save_evidence(
        tmp_path / "training.json",
        {
            "request": training_input.model_dump(mode="json"),
            "result": result.model_dump(mode="json"),
            "oracle_calls": calls,
            "original_trajectory_training_reproduced": False,
        },
    )
    assert result.model == "scalar-recovery-grid-training-adapted-v1"
    grid = (1, 1.5, 2, 2.5, 3)
    assert len(calls) == 10  # two samples at ALL five grid states, no rollouts
    assert tuple(row["result"]["energy_mwh"] for row in calls) == grid * 2
    assert all(row["result"]["status"] == "optimal" for row in calls)
    assert result.future_costs[0].knots_mwh == grid
    assert result.future_costs[0].costs_cny == pytest.approx(
        (20, 10, 0, -10, -20), abs=1e-6
    )
    assert result.future_costs[1].costs_cny == (0, 0)
    # Away from feasibility endpoints, the dual is the analytic derivative -c.
    for row in calls:
        if 1 < row["result"]["energy_mwh"] < 3:
            assert row["result"]["marginal_cny_per_mwh"] == pytest.approx(
                -row["request"]["prices_cny_per_mwh"][0], abs=1e-6
            )


def test_paired_recovery_components_and_point_band_diagnostic(training_input, tmp_path):
    oracle = ConvexStorageRecourse()
    training = train_safcf_recovery(
        training_input.physical,
        training_input.samples,
        oracle,
        grid_points=training_input.grid_points,
    )
    frozen = training.model_dump_json()
    actual = SAFCFPriceScenario(seed=1, prices_cny_per_mwh=(50, 80))
    rows = []
    variants = (
        ("online-only", 0, (2.5, 2), 10),
        ("offline-only", 1, (1, 2), 55),
        ("safcf", 0.25, (2.5, 2), 10),
        ("safcf", 0.75, (1, 2), 55),
        ("myopic", 0, (1, 2), 55),
    )
    for band in ("reachable-adapted", "original-point"):
        for policy, weight, expected_path, expected_cost in variants:
            forecast_calls, recourse_calls = [], []

            def forecast(history, horizon, count, seed):
                forecast_calls.append({"history": history, "horizon": horizon})
                # An explicit analytic forecast, independent of the actual object.
                return ((80.0,) * horizon,) * count

            def online(request, energy):
                recourse_calls.append(energy)
                return oracle(request, energy)

            settings = SAFCFRecoverySettings(
                band=band,
                policy=policy,
                offline_weight=weight,
                scenario_count=1,
                online_grid_points=5,
                online_update_steps=1,
            )
            result = run_safcf_recovery(
                training, actual, 1.5, (30, 40, 50), settings, online, forecast
            )
            rows.append(
                {
                    "result": result.model_dump(mode="json"),
                    "forecast_calls": forecast_calls,
                    "online_recourse_calls": recourse_calls,
                }
            )
            # Persist before assertions so a failed numerical check retains its run.
            save_evidence(
                tmp_path / "recovery.json",
                {
                    "training_request": training_input.model_dump(mode="json"),
                    "training": training.model_dump(mode="json"),
                    "actual": actual.model_dump(mode="json"),
                    "initial_energy_mwh": 1.5,
                    "history_prices": [30, 40, 50],
                    "forecast": "fixed 80 CNY/MWh analytic fixture; not ARIMA",
                    "original_mechanism_acceptance": "unknown",
                    "runs": rows,
                },
            )
            if band == "original-point":
                expected_path, expected_cost = (2, 2), 25
            assert result.complete
            assert not result.original_network_reproduction
            assert tuple(s.energy_after_mwh for s in result.steps) == pytest.approx(
                expected_path, abs=1e-7
            )
            assert result.total_cost_cny == pytest.approx(expected_cost, abs=1e-6)
            assert training.model_dump_json() == frozen  # no online retraining
            if policy in ("offline-only", "myopic"):
                assert forecast_calls == recourse_calls == []
            else:
                assert forecast_calls == [
                    {"history": (30, 40, 50, 50), "horizon": 1},
                    {"history": (30, 40, 50, 50, 80), "horizon": 0},
                ]
                assert len(recourse_calls) == 5
            for step in result.steps:
                # Independent ideal-efficiency energy and trading-cost identities.
                assert step.energy_after_mwh == pytest.approx(
                    step.energy_before_mwh - step.storage_output_mw, abs=1e-8
                )
                assert abs(step.storage_output_mw) <= 1 + 1e-8
                assert step.cost_cny == pytest.approx(
                    -actual.prices_cny_per_mwh[step.index] * step.storage_output_mw,
                    abs=1e-6,
                )


def test_unreachable_literal_point_retains_failed_recovery(training_input, tmp_path):
    oracle = ConvexStorageRecourse()
    training = train_safcf_recovery(
        training_input.physical, training_input.samples, oracle, grid_points=5
    )

    def forbidden(*args):
        raise AssertionError("myopic diagnostic must not forecast or fit online")

    actual = SAFCFPriceScenario(seed=1, prices_cny_per_mwh=(50, 80))
    result = run_safcf_recovery(
        training,
        actual,
        0,
        (30, 40, 50),
        SAFCFRecoverySettings(band="original-point", policy="myopic"),
        forbidden,
        forbidden,
    )
    save_evidence(
        tmp_path / "unreachable.json",
        {
            "training_request": training_input.model_dump(mode="json"),
            "training": training.model_dump(mode="json"),
            "actual": actual.model_dump(mode="json"),
            "initial_energy_mwh": 0,
            "history_prices": [30, 40, 50],
            "result": result.model_dump(mode="json"),
        },
    )
    assert not result.complete
    assert result.terminal_error_mwh == 2
    assert tuple(s.status for s in result.steps) == ("infeasible", "infeasible")
    assert all(s.energy_after_mwh == 0 for s in result.steps)


def test_observed_scenario_weight_matches_analytic_ratio():
    from math import exp

    # Euclidean distances 1 and 2 at temperature 1 give ratio exp(1).
    weights = observed_scenario_weights((0, 0), ((1, 0), (0, 2)), 1)
    assert weights == pytest.approx((1 / (1 + exp(-1)), 1 / (1 + exp(1))))
