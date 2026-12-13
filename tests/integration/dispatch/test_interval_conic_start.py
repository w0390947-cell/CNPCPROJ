"""A suggested storage direction must never become a constraint on the real solve."""

from time import monotonic

import numpy as np
import pytest
from pyscipopt import Model

from oilfield_energy.modules.dispatch.adapters import interval_conic_start
from oilfield_energy.modules.dispatch.adapters.interval_conic_start import IntervalConicStart, apparent_limit
from oilfield_energy.modules.dispatch.adapters.interval_scip import SCIP_FEASIBILITY_TOLERANCE, solve_intervals
from oilfield_energy.modules.dispatch.contracts import IntervalDispatchInput, IntervalStorage


@pytest.mark.parametrize(("x_offset", "y_offset", "expire", "expected"), [
    pytest.param(0.79, 1.58, False, [False, True], id="only-original-feasible"),
    pytest.param(2, 0, False, [True], id="only-clipped-feasible"),
    pytest.param(0.4, 0, False, [True], id="both-feasible-prefer-clipped"),
    pytest.param(2, 3, False, [False, False], id="neither-feasible"),
    pytest.param(0, 3, False, [False], id="identical-points"),
    pytest.param(0.79, 1.58, True, [False], id="fallback-budget-exhausted"),
])
def test_candidate_submission_checks_coupled_equality(monkeypatch, x_offset, y_offset, expire, expected):
    tol = SCIP_FEASIBILITY_TOLERANCE
    raw = np.array([1 + x_offset * tol, 1 + y_offset * tol])
    monkeypatch.setattr(interval_conic_start, "_solve_cones", lambda *args: raw)
    submit = interval_conic_start.submit_original_point
    attempts = []
    now = 0
    monkeypatch.setattr(interval_conic_start, "monotonic", lambda: now)

    def observe(model, variables, values):
        nonlocal now
        assert np.array_equal(values, raw if attempts else [1, raw[1]])
        attempts.append(submit(model, variables, values))
        if expire:
            now = 1
        return attempts[-1]

    monkeypatch.setattr(interval_conic_start, "submit_original_point", observe)
    model = Model()
    try:
        model.setRealParam("numerics/feastol", tol)
        x = model.addVar(lb=0, ub=1)
        y = model.addVar(lb=0, ub=2)
        model.addCons(y == x)
        assert IntervalConicStart((1.0,), {}).submit(model, deadline=1) == any(expected)
        assert attempts == expected
        assert model.getNSols() == int(any(expected))
    finally:
        model.free()


def test_original_disk_rejects_an_inaccurate_conic_point():
    model = Model()
    try:
        active = model.addVar(lb=0, ub=2)
        reactive = model.addVar(lb=0, ub=2)
        model.addCons(reactive == 0)
        model.setObjective(-active)
        start = IntervalConicStart((1.0,), {})
        apparent_limit(model, active, reactive, 1, start)
        row = next(iter(start.cones))
        start.cones[row] = (2, active, reactive)
        assert not start.submit(model, monotonic() + 2)
        assert model.getNSols() == 0
        start.cones[row] = (1, active, reactive)
        assert start.submit(model, monotonic() + 2)
        assert model.getSolVal(model.getBestSol(), active) == pytest.approx(1)
    finally:
        model.free()


def test_feasibility_start_preserves_the_scip_objective(monkeypatch):
    solve = interval_conic_start._solve_cones

    def observe(matrix, rhs, objective, cones, deadline):
        np.testing.assert_array_equal(objective, [0.0])
        return solve(matrix, rhs, objective, cones, deadline)

    monkeypatch.setattr(interval_conic_start, "_solve_cones", observe)
    model = Model()
    try:
        active = model.addVar(lb=0.25, ub=1)
        model.setObjective(active, "minimize")
        start = IntervalConicStart((1.0,), {}, feasibility_only=True)
        assert start.submit(model, monotonic() + 2)
        assert active.getObj() == 1.0
        model.hideOutput()
        model.optimize()
        assert model.getVal(active) == pytest.approx(0.25)
    finally:
        model.free()


def test_infeasible_suggested_modes_leave_the_full_energy_task_feasible(monkeypatch):
    # Charging in BOTH periods is mandatory. The earlier window suggested discharge.
    history = {("pcs", 15): False, ("pcs", 30): False, ("retired", 15): True}
    accepted = []
    submit = IntervalConicStart.submit

    def observe(start, model, deadline):
        outcome = submit(start, model, deadline)
        accepted.append(outcome)
        return outcome

    monkeypatch.setattr(IntervalConicStart, "submit", observe)
    inputs = IntervalDispatchInput(
        buses=("pcc",), pcc="pcc", base_mva=10, branches=(), renewables=(),
        storage=(IntervalStorage("pcs", "pcc", 1, 0, 1, 0, 1, 1, terminal_mwh=0.5),),
        p_load_mw=((1,), (1,)), q_load_mvar=((0,), (0,)), purchase_price=(100, 200),
        step_minutes=15, min_voltage_pu=0.95, max_voltage_pu=1.05, pcc_max_mw=5,
        min_power_factor=0.9, storage_throughput_price=0, solver_seconds=5,
    )
    result = solve_intervals(inputs, storage_modes=history)
    assert accepted == [False]
    assert result.status in ("optimal", "gaplimit")
    assert result.storage_energy_mwh["pcs"][-1] == pytest.approx(0.5, abs=1e-6)
    assert history == {("pcs", 15): True, ("pcs", 30): True}


def test_expiration_or_optional_solver_failure_leaves_scip_available(monkeypatch):
    def unavailable(*args):
        raise RuntimeError("factorization failed")

    monkeypatch.setattr(interval_conic_start, "DefaultSolver", unavailable)
    model = Model()
    try:
        x = model.addVar(lb=0, ub=1)
        model.setObjective(-x)
        start = IntervalConicStart((1.0,), {})
        assert not start.submit(model, monotonic() - 1)
        assert not start.submit(model, monotonic() + 2)
        model.hideOutput()
        model.optimize()
        assert model.getVal(x) == 1
    finally:
        model.free()
