from dataclasses import replace
from math import sqrt

import pytest

from oilfield_energy.bootstrap.adapters import single_interval
from oilfield_energy.bootstrap.adapters.single_fleet_execution import preview_fleet
from oilfield_energy.bootstrap.adapters.single_fleet_input import profile_load_events
from oilfield_energy.modules.power_flow.api import DailyPowerFactorLine
from oilfield_energy.modules.dispatch.contracts import IntervalNoSolution, UncertifiedIntervalPlan
from oilfield_energy.modules.studies.contracts import (
    RandomExecutionEvent,
    ScenarioEvent,
    SecondInputPolicy,
)
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.workflows.research_case.contracts import LocalOperatingRules

from tests.integration.service.test_fleet_submission import (
    mixed_storage_profile,
    startup_profile,
)


def run(case, *, storage=False, wind_error=0, load_error=0, single_solve_seconds=None, single_objective=None):
    return run_simulation(
        ResearchSimulationRequest(
            region="A",
            steps=4,
            storage_enabled=storage,
            sample_step_seconds=10,
            disturbance={"load_fraction": load_error, "renewable_fraction": wind_error},
            solver={"single_solve_seconds": single_solve_seconds, "single_objective": single_objective},
        ),
        input_case=case,
    )


def passive(p=2, q=0.1):
    case = startup_profile("A", p, q)
    return replace(
        case,
        region=case.region.model_copy(update={"resources": []}),
        study=case.study.model_copy(
            update={"wind": (), "rolling_horizon_intervals": 1}
        ),
    )


def check(result, code):
    return next(c for c in result.validation_items if c.code == code)


def test_daily_line_assessment_allows_pointwise_shortfalls_in_either_mode():
    case = passive(p=2, q=1.1)
    line = DailyPowerFactorLine(
        branch_id=case.study.network["branches"][0]["branch_id"],
        label="Incomer", station_bus="load",
    )
    assert run(case).single_execution.completed_minutes == 0
    study = type(case.study).model_validate({
        **case.study.model_dump(), "daily_power_factor_lines": [line.model_dump()],
    })
    optimized = run(replace(case, study=study))
    local = run(replace(case, study=study.model_copy(update={"local_rules": LocalOperatingRules()})))
    assert optimized.single_execution.completed_minutes == 60
    assert check(optimized, "SINGLE_SAFETY_CONTINUATION").passed
    assert check(optimized, "DAILY_LINE_POWER_FACTOR").assessment_status == "unknown"
    for result in (optimized, local):
        safety = result.execution_network
        assert safety.basis == "sampled_ac_points" and safety.completed_minutes == 60 and safety.stop is None
        assert all(row.assessed_minutes == 60 for row in safety.checks)
        assert {row.kind: row.violation_minutes for row in safety.checks} == {
            "reverse_flow": 0, "import_below_minimum": 0, "import_above_maximum": 0,
            "voltage": 0, "branch_capacity": 0, "power_factor": 60,
        }
        evidence = result.daily_power_factor
        assert evidence.pcc_warning_minutes == 60
        (row,) = evidence.rows
        assert row.status == "incomplete" and row.metered_minutes == 60
        assert row.import_mwh == pytest.approx(2)
        assert row.reactive_import_mvarh == pytest.approx(1.1)


@pytest.mark.parametrize("first_load,accepted", [(2.01, 4), (2.12, 3)])
def test_external_tolerance_window_length_and_missing_first_window(
    first_load, accepted
):
    case = passive()
    cert = preview_fleet(
        case, region="A", storage_enabled=False
    ).initial_network.certificate
    target = tuple((v.low + v.high) / 2 for v in (cert.pcc_p_mw, cert.pcc_q_mvar))
    case = replace(
        case,
        pcc_target=(target[0] - 0.01, target[1]),
        study=case.study.model_copy(
            update={"p_load_mw": ((0, first_load),) + ((0, 2),) * 3}
        ),
    )
    result = run(case)
    proof = result.single_execution.unified
    item = check(result, "SINGLE_TARGET_ACCEPTANCE")
    assert item.actual == accepted and item.limit == 4
    assert item.passed == (accepted == 4) == result.executive_summary.overall_passed
    assert all(len(p.result.time_minutes) == 1 for p in proof.economic_proposals)


def test_measured_generation_above_firm_forecast_has_a_structured_result():
    case = startup_profile(
        "A", 2, 0.1, initial_p={"source": "measured", "value": 0.46528166}
    )
    result = run(case, wind_error=0.1)
    execution = result.single_execution
    assert execution.initial_network.startup.certified
    initial_mw = execution.initial_state.active_power_mw["wind_0"]
    assert initial_mw == 0.46528166
    domain = execution.unified.domain
    opening = domain.opening_renewable_availability["wind_0"]
    wind = next(resource for resource in domain.devices.resources if resource.resource_id == "wind_0")
    minimum_end_mw = max(
        initial_mw - wind.ramp_p_mw,
        initial_mw + wind.alpha_p * (wind.p.low - initial_mw),
    )
    assert opening.start_mw >= initial_mw
    assert opening.end_mw < minimum_end_mw
    assert execution.completed_minutes == 0
    assert "infeasible" in execution.unified.reason
    result = type(result).model_validate_json(result.model_dump_json())
    assert check(result, "SINGLE_CYCLE_TRACKING").assessment_status == "not_computed"
    assert check(result, "SINGLE_SAFETY_CONTINUATION").assessment_status == "unknown"
    assert not result.executive_summary.overall_passed


def test_curtailed_standby_is_certified_for_all_minutes():
    result = run(startup_profile("A", 0.2, 0.03))
    assert result.single_execution.completed_minutes == 60
    assert result.single_execution.unified.domain.terminal_command.p_mw[0] < 0.2
    assert check(result, "SINGLE_SAFETY_CONTINUATION").passed


def test_purchase_cost_integrates_the_ramp_and_exposes_solver_bounds():
    case = startup_profile("A", 2, 0.1, initial_p={"source": "measured", "value": 0})
    result = run(case)
    proposal = result.single_execution.unified.economic_proposals[0]
    witness = proposal.pq_witness
    device = witness.inputs.devices.resources[0]
    p, q = witness.inputs.initial.p_mw[0], witness.inputs.initial.q_mvar[0]
    price = case.study.purchase_price

    def sent(wind_p, wind_q):
        # Low-current root of the two-bus branch-flow quadratic, on a 10 MVA base.
        load_p, load_q = (2 - wind_p) / 10, (0.1 - wind_q) / 10
        r, x = 0.0001, 0.0002
        b, c = 1 - 2 * (r * load_p + x * load_q), load_p**2 + load_q**2
        current_sq = 2 * c / (b + sqrt(b * b - 4 * (r * r + x * x) * c))
        return 10 * (load_p + r * current_sq)

    cost = 0.0
    for t, commands in enumerate(witness.commands):
        for command in commands:
            before = sent(p, q)
            p += device.alpha_p * (command.p_mw[0] - p)
            q += witness.inputs.devices.alpha_q * (command.q_mvar[0] - q)
            cost += price[t] * (before + sent(p, q)) / 120
        p, q = witness.endpoints[t].p_mw[0], witness.endpoints[t].q_mvar[0]
        cost += (
            price[t]
            * sent(p, q)
            * (witness.inputs.planning_minutes - len(commands))
            / 60
        )
    assert proposal.result.economic_cost_cny == pytest.approx(cost, abs=1e-6)
    assert check(result, "NOMINAL_PATH_AC").actual == 60
    evidence = result.solver["optimized"]
    assert (
        evidence["relative_gap"] >= 0
        and evidence["model_lower_bound_cny"] <= evidence["model_objective_cny"] + 1e-6
    )


@pytest.mark.parametrize("single_objective", [None, "purchased_energy"])
def test_custom_budget_reaches_each_rolling_solve(single_objective):
    budgets = (20.5, 60, 120)
    result = run(passive(), single_solve_seconds=budgets, single_objective=single_objective)
    quality = result.computation_quality
    assert quality.policy.solve_seconds == budgets
    assert quality.reference_optimizations["optimized"][0].attempts[0].budget_seconds == budgets[0]
    assert set(quality.rolling_optimizations) == {0, 15, 30, 45}
    assert all(row.attempts[0].budget_seconds == budgets[0] for row in quality.rolling_optimizations.values())
    if single_objective == "purchased_energy":
        assert result.execution_bill.metered_minutes == 60
        assert all(row.attempts[0].objective_mwh == pytest.approx(.5, abs=1e-4)
                   for row in quality.rolling_optimizations.values())


def test_optional_cost_refinement_does_not_discard_certified_purchase_plan(monkeypatch):
    original = single_interval.solve_intervals
    secondary_budgets = []

    def solve(inputs, **kwargs):
        if inputs.purchase_energy_limit_mwh is not None:
            secondary_budgets.append(inputs.solver_seconds)
            raise IntervalNoSolution("timelimit")
        return original(inputs, **kwargs)

    monkeypatch.setattr(single_interval, "solve_intervals", solve)
    result = run(passive(), single_objective="purchased_energy", single_solve_seconds=(15, 25, 45))
    assert result.execution_bill.metered_minutes == 60
    quality = result.computation_quality
    reference, = quality.reference_optimizations["optimized"]
    records = (reference, *quality.rolling_optimizations.values())
    assert len(secondary_budgets) == len(records) == 5
    for remaining, record in zip(secondary_budgets, records, strict=True):
        selected = record.attempts[record.selected_attempt - 1]
        assert selected.feasible
        assert selected.secondary_status == "rejected"
        assert 0 < remaining <= selected.budget_seconds


@pytest.mark.parametrize("wind_error", [0, 0.01])
def test_short_rolling_window_prices_the_declared_load_interpolation(wind_error):
    case = passive()
    case = replace(
        case,
        study=case.study.model_copy(
            update={
                "p_load_mw": ((0, 2), (0, 2.4), (0, 2.2), (0, 2.2)),
                "forecast_interpolation": "linear",
            }
        ),
    )
    result = run(case, wind_error=wind_error)
    proof = result.single_execution.unified
    assert proof.domain.research.forecast_interpolation == "linear"
    assert proof.steps[0].simulation.external.samples[-1].load_p_mw[1] == pytest.approx(2 + 0.4 / 15)
    proposals = proof.economic_proposals
    assert len(proposals) == 4
    for period, proposal in enumerate(proposals):
        loads = case.study.p_load_mw
        first, last = loads[period][1], loads[min(period + 1, 3)][1]
        # For this short low-resistance feeder, losses are below 0.01% of demand.
        energy = 0.25 * (first + last) / 2
        assert proposal.result.economic_cost_cny == pytest.approx(
            energy * case.study.purchase_price[period], rel=0.0001
        )


@pytest.mark.parametrize("wind,load_error", [(False, 0), (True, 0), (True, 0.002)])
def test_wind_disturbance_keeps_the_declared_load_curve(wind, load_error):
    case = startup_profile("A", 2, 0.1) if wind else passive()
    study = case.study.model_copy(update={
        "p_load_mw": ((0, 2),) + ((0, 4),) * 3,
        "q_load_mvar": ((0, 0.1),) + ((0, 0.2 if wind else 0.1),) * 3,
        "wind": tuple(d.model_copy(update={"available_mw": (0.25, 0.3, 0.4, 0.5)}) for d in case.study.wind),
        "purchase_price": (400,) * 4, "rolling_horizon_intervals": 1,
    })
    case = replace(case, study=study)
    nominal, varied = (run(case, wind_error=amplitude, load_error=load_error) for amplitude in (0, 0.01))
    for amplitude, result in ((0, nominal), (0.01, varied)):
        preview = preview_fleet(case, region="A", storage_enabled=False, external_policy=SecondInputPolicy(
            load_fraction=load_error, renewable_fraction=amplitude, step_seconds=10,
        ))
        assert preview.initial_network.observation == result.single_execution.initial_network.observation
    base, changed = (r.single_execution.unified for r in (nominal, varied))
    assert len(base.steps) == len(changed.steps) == 60, (base.reason, changed.reason)
    assert [f.loads for f in base.domain.forecasts] == [f.loads for f in changed.domain.forecasts]
    different_wind = False
    for before, after in zip(base.steps, changed.steps, strict=True):
        assert before.observed.loads == after.observed.loads
        if not wind:
            assert tuple(bus.p_mw.low for bus in after.observed.loads) == study.p_load_mw[after.step // 15]
            assert before.simulation.closing_network == after.simulation.closing_network
        for i, (a, b) in enumerate(zip(before.simulation.external.samples, after.simulation.external.samples, strict=True)):
            assert a.load_p_mw == b.load_p_mw and a.load_q_mvar == b.load_q_mvar
            if load_error == 0:
                period = min((60 * before.step + i * 10) // 900, 3)
                assert b.load_p_mw == study.p_load_mw[period] and b.load_q_mvar == study.q_load_mvar[period]
            different_wind |= a.available_mw != b.available_mw
    assert different_wind == wind
    if load_error:
        closing = changed.steps[14]
        forecast = closing.cycle_evidence.endpoint_network.pcc_p_mw
        actual = closing.simulation.tracking_endpoint.pcc_p_mw
        assert forecast.low <= actual.low <= actual.high <= forecast.high
        assert closing.simulation.network[-1].pcc_p_mw.low > forecast.high
        assert closing.first_forecast_excursion is None
        clean_load = run(case, wind_error=0.01).single_execution.unified
        assert [f.generation for f in clean_load.domain.forecasts] == [f.generation for f in changed.domain.forecasts]
        for clean, noisy in zip(clean_load.steps, changed.steps, strict=True):
            assert [s.available_mw for s in clean.simulation.external.samples] == [
                s.available_mw for s in noisy.simulation.external.samples
            ]
    if not wind:
        local = run(replace(case, study=case.study.model_copy(update={"local_rules": LocalOperatingRules()})))
        assert nominal.execution_bill.comparison_input_sha256 == local.execution_bill.comparison_input_sha256
        assert varied.execution_bill.comparison_input_sha256 != local.execution_bill.comparison_input_sha256
        assert nominal.execution_bill.full_period_cost_cny == pytest.approx(local.execution_bill.full_period_cost_cny)
        assert nominal.execution_bill.metered_charges.purchased_mwh == pytest.approx(3.5, rel=0.0001)
        for result in (nominal, varied):
            assert result.executive_summary.overall_passed
            assert result.executive_summary.reference_plan_cost_cny == pytest.approx(1400.05, abs=0.005)
            costs = [p.result.economic_cost_cny for p in result.single_execution.unified.economic_proposals]
            assert costs == pytest.approx([200, 400, 400, 400], rel=0.0001)


def test_storage_supplies_main_plan_under_the_import_limit():
    case = mixed_storage_profile()
    case = replace(
        case,
        study=case.study.model_copy(
            update={
                "p_load_mw": ((0, 2.45),) + ((0, 2.55),) * 3,
                "pcc_max_mw": 2,
                "storage": case.study.storage[:1],
            }
        ),
        region=case.region.model_copy(update={"resources": case.region.resources[:2]}),
    )
    result = run(case, storage=True)
    assert "baseline_economic_cost_cny" not in result.comparison
    assert all(p.p_grid_optimized_mw <= 2 for p in result.timeseries)
    assert check(result, "AC_NETWORK").passed and len(result.timeseries) == 4
    assert "baseline" not in result.solver


def test_terminal_tolerance_survives_planning_and_deadline():
    case = mixed_storage_profile()
    storage = case.study.storage[0].model_copy(
        update={"power_mw": 0.01, "terminal_mwh": 1.02}
    )
    asset = case.region.resources[1].model_copy(update={"capacity": 0.01})
    case = replace(
        case,
        region=case.region.model_copy(
            update={"resources": [case.region.resources[0], asset]}
        ),
        study=case.study.model_copy(
            update={"storage": (storage,), "terminal_energy_tolerance_mwh": 0.03}
        ),
    )
    result = run(case, storage=True)
    assert check(result, "AC_NETWORK").passed
    assert result.single_execution.completed_minutes == 60
    assert check(result, "SINGLE_HARD_TASK").passed


def test_active_import_rating_does_not_impose_an_undeclared_reactive_limit():
    case = passive(0.7, 1.2)
    result = run(
        replace(
            case,
            study=case.study.model_copy(
                update={"min_power_factor": 0.45, "pcc_max_mw": 1}
            ),
        )
    )
    assert result.executive_summary.overall_passed
    assert all(
        p.p_grid_optimized_mw < 1 < p.q_grid_optimized_mvar for p in result.timeseries
    )


def test_failed_planning_and_unexecuted_ac_have_separate_status():
    case = passive()
    result = run(
        replace(
            case,
            study=case.study.model_copy(
                update={
                    "pcc_max_mw": 2.5,
                    "p_load_mw": ((0, 2), (0, 4), (0, 2), (0, 2)),
                }
            ),
        )
    )
    assert check(result, "REFERENCE_PLAN").assessment_status == "unknown"
    assert check(result, "AC_NETWORK").assessment_status == "not_computed"


def test_economic_fallback_executes_through_service_after_reference_failure(monkeypatch):
    def unavailable(*args, **kwargs):
        raise UncertifiedIntervalPlan("reference timed out", ac_assessed=False, budget_exhausted=True)

    monkeypatch.setattr(single_interval.IntervalNumericalPorts, "propose_with_network", unavailable)
    result = run(mixed_storage_profile(), storage=True, single_objective="purchased_energy")
    execution = result.single_execution
    proof = execution.unified
    assert proof.domain.finite_backup.source == "linear_ac_dispatch"
    assert execution.completed_minutes == 60
    assert all(row.tracking_committed is False for row in proof.steps)
    assert proof.tracking_status in {"not_assessed", "not_applicable"}
    assert check(result, "SINGLE_SAFETY_CONTINUATION").passed
    assert check(result, "SINGLE_HARD_TASK").passed
    assert check(result, "REFERENCE_PLAN").assessment_status == "unknown"
    assert {window.reason for window in proof.planning_windows} == {"reference timed out"}
    assert result.execution_bill.metered_minutes == 60
    assert result.execution_bill.full_period_purchased_mwh > 0
    restored = type(result).model_validate_json(result.model_dump_json())
    assert restored.single_execution.unified.domain.finite_backup == proof.domain.finite_backup
    assert restored.execution_bill == result.execution_bill


def test_midnight_clock_minutes_select_only_the_following_day():
    case = passive()
    study = case.study.model_copy(
        update={"start": case.study.start.replace(hour=23, minute=45)}
    )
    event = ScenarioEvent(
        event_id="next",
        event_type="load_surge",
        target="A",
        time_axis="clock_minute",
        start=0,
        end=15,
        magnitude=1.1,
    )
    adjusted = profile_load_events(study, "A", [event])
    assert [p[1] for p in adjusted.p_load_mw] == [2, 2.2, 2, 2]
    for start, expected in [(1440, [2, 2.2, 2, 2]), (1425, [2.2, 2.2, 2, 2])]:
        crossing = ScenarioEvent.model_validate(
            {**event.model_dump(), "start": start, "end": 1455}
        )
        adjusted = profile_load_events(study, "A", [crossing])
        assert [p[1] for p in adjusted.p_load_mw] == expected


def test_transient_load_event_on_a_held_baseline_records_excursion_and_recertifies():
    event = RandomExecutionEvent(
        event_id="pulse",
        event_type="random_disturbance",
        target="A",
        start_second=20,
        end_second=50,
        load_fraction=0.2,
    )
    result = run(replace(passive(), execution_events=(event,)))
    assert result.single_execution.completed_minutes == 60
    first = result.single_execution.unified.steps[0]
    assert first.first_forecast_excursion.second == 20
    assert first.first_forecast_excursion.constraint == "minute_load"
    assert first.external_continuation == "certified"
    assert check(result, "SINGLE_SAFETY_CONTINUATION").passed
