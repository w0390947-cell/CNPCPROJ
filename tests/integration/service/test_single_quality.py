"""Quality evidence from the certified single-grid interval planner."""

from dataclasses import replace

import pytest

from oilfield_energy.bootstrap.adapters import single_interval
from oilfield_energy.modules.dispatch.contracts import IntervalNoSolution
from oilfield_energy.service import ResearchSimulationRequest, SimulationRequest, SimulationResult, run_simulation
from tests.integration.service.test_fleet_submission import startup_profile


def run(*, seconds=0.001):
    case = startup_profile("A", 2, 0.1)
    study = case.study.model_copy(update={"rolling_horizon_intervals": 1})
    return run_simulation(
        ResearchSimulationRequest(
            region="A", steps=4, sample_step_seconds=10,
            solver={"time_limit_seconds": seconds},
            disturbance={"load_fraction": 0, "renewable_fraction": 0},
        ),
        input_case=replace(case, study=study),
    )


def test_fleet_reference_and_rolling_quality_ignore_fixed_request_budget():
    result = run()
    quality = result.computation_quality
    assert result.executive_summary.overall_passed
    assert result.single_execution.completed_minutes == 60
    assert result.single_execution.policy.computation_quality == quality.policy
    assert not quality.reference_coordination
    assert set(quality.reference_optimizations) == {"optimized"}
    assert set(quality.rolling_optimizations) == {0, 15, 30, 45}
    rows = [row[-1] for row in quality.reference_optimizations.values()]
    rows.extend(quality.rolling_optimizations.values())
    for row in rows:
        assert row.status == "satisfied"
        assert row.selected_attempt == 1
        assert row.attempts[0].budget_seconds == 180
        assert row.attempts[0].model_lower_bound_cny <= row.attempts[0].objective_cny + 1e-6
    assert result.executive_summary.reference_plan_cost_cny is not None
    assert "optimized_economic_cost_cny" not in result.comparison
    assert "baseline_economic_cost_cny" not in result.comparison
    assert all("p_grid_baseline_mw" not in point.model_dump() for point in result.timeseries)
    recorded = SimulationResult.model_validate_json(result.model_dump_json())
    assert recorded.computation_quality == quality
    assert recorded.single_execution.completed_minutes == 60


def test_quality_exhaustion_keeps_certified_plan_and_marks_precision_unknown(monkeypatch):
    original = single_interval.solve_intervals

    def limited(*args, **kwargs):
        return replace(original(*args, **kwargs), status="timelimit", relative_gap=0.2)

    monkeypatch.setattr(single_interval, "solve_intervals", limited)
    result = run()
    quality = result.computation_quality
    row = quality.reference_optimizations["optimized"][-1]
    assert row.status == "budget_exhausted"
    assert [attempt.budget_seconds for attempt in row.attempts] == [180, 600, 1800]
    assert result.timeseries and not result.executive_summary.overall_passed
    checks = {check.code: check for check in result.validation_items}
    assert checks["AC_NETWORK"].passed
    assert checks["REFERENCE_OPTIMIZATION_QUALITY"].assessment_status == "unknown"
    assert checks["SINGLE_ROLLING_OPTIMIZATION_QUALITY"].assessment_status == "unknown"


def test_quality_report_survives_budget_exhaustion_without_an_ac_candidate(monkeypatch):
    def no_candidate(*_args, **_kwargs):
        raise IntervalNoSolution("timelimit")

    monkeypatch.setattr(single_interval, "solve_intervals", no_candidate)
    result = run()
    row = result.computation_quality.reference_optimizations["optimized"][0]
    assert row.status == "budget_exhausted"
    assert all(not attempt.feasible for attempt in row.attempts)
    assert [attempt.budget_seconds for attempt in row.attempts] == [180, 600, 1800]
    assert not result.timeseries
    assert next(check for check in result.validation_items if check.code == "AC_NETWORK").assessment_status == "not_computed"


def test_removed_scenario_is_rejected_even_with_quality_policy():
    with pytest.raises(ValueError, match="scenario_type"):
        SimulationRequest(scenario_type="communication_fault", solver={"quality_policy": "quality-first-v1"})
