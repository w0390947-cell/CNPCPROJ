"""Check signed minute integration on the same bus against analytic energies."""

from math import isclose

import pytest
from pyscipopt import Model

from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.dispatch.adapters.interval_incumbent import IntervalIncumbent
from oilfield_energy.modules.dispatch.api import pq_witness_violation, replay_pq_storage
from oilfield_energy.modules.dispatch.contracts import JOINT_PQ_MODEL, PQPlanningInput
from oilfield_energy.modules.dispatch.scip import StorageEndpoints, bind_joint_pq
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeResource,
    TubeStorage,
)


def test_retry_rechecks_numeric_incumbent_in_the_new_model():
    incumbent = IntervalIncumbent("same-window")
    first = Model()
    first.hideOutput()
    x = first.addVar(lb=0, ub=1)
    first.setObjective(x, "maximize")
    first.optimize()
    incumbent.capture(first, first.getBestSol())
    first.free()

    for maximum, expected in ((1, 1), (0.5, 0)):
        retry = Model()
        x = retry.addVar(lb=0, ub=1)
        retry.addCons(x * x <= maximum)
        incumbent.submit(retry)
        assert retry.getNSols() == expected
        retry.free()


@pytest.mark.parametrize("minimum, feasible", [(0.0, True), (0.7, False)])
def test_fixed_reactive_channel_preserves_active_ceiling_and_endpoint_bounds(minimum, feasible):
    device = TubeResource(
        resource_id="pv", bus="b", kind="pv", p=Interval(low=0, high=1),
        q=Interval(low=0, high=0), s_mva=1, alpha_p=1, ramp_p_mw=1,
    )
    inputs = PQPlanningInput(
        version=JOINT_PQ_MODEL,
        devices=MultiDeviceModel(resources=(device,), storages=(), context_id="analytic",
                                 alpha_q=1, aggregate_q_ramp_mvar=1, step_minutes=1),
        initial=MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={}),
        planning_steps=1, planning_minutes=2, transition_minutes=1,
        p_ceiling_mw=((1,), (1,), (0.6,)), polygon_sides=16, reserve_fraction=0.1,
    )
    model = Model("held-ceiling")
    model.hideOutput()
    endpoint = model.addVar(lb=minimum, ub=1)
    plan = bind_joint_pq(model, inputs, {"pv": [endpoint]}, {"pv": [0.0]}, {}, name="pv")
    model.setObjective(endpoint, "maximize")
    model.optimize()
    if feasible:
        assert model.getStatus() == "optimal"
        assert model.getVal(endpoint) == pytest.approx(0.6)
        assert pq_witness_violation(plan.witness(model, model.getBestSol())) < 1e-9
    else:
        assert model.getStatus() == "infeasible"


def test_opposite_pcs_reversals_are_integrated_separately():
    devices = MultiDeviceModel(
        resources=tuple(
            TubeResource(
                resource_id=key,
                bus="same-bus",
                kind="storage",
                p=Interval(low=-2, high=2),
                q=Interval(low=0, high=0),
                s_mva=3,
                alpha_p=1,
                ramp_p_mw=4,
            )
            for key in ("a", "b")
        ),
        storages=(
            TubeStorage(
                resource_id="a",
                energy_mwh=Interval(low=0, high=2),
                eta_charge=0.9,
                eta_discharge=0.75,
            ),
            TubeStorage(
                resource_id="b",
                energy_mwh=Interval(low=0, high=3),
                eta_charge=0.8,
                eta_discharge=0.9,
            ),
        ),
        context_id="analytic",
        alpha_q=1,
        aggregate_q_ramp_mvar=1,
        step_minutes=1,
    )
    inputs = PQPlanningInput(
        version=JOINT_PQ_MODEL,
        devices=devices,
        initial=MultiDeviceState(
            p_mw=(1, -1),
            q_mvar=(0, 0),
            storage_energy_mwh={"a": 1, "b": 2},
        ),
        planning_steps=1,
        planning_minutes=3,
        transition_minutes=1,
        p_ceiling_mw=((2, 2),) * 4,
        polygon_sides=16,
        reserve_fraction=0.1,
    )
    model = Model("independent-fleet")
    model.hideOutput()
    model.setRealParam("numerics/feastol", 1e-9)
    energy = {key: model.addVar(ub=3) for key in ("a", "b")}
    plan = bind_joint_pq(
        model,
        inputs,
        {"a": [-1.0], "b": [1.0]},
        {"a": [0.0], "b": [0.0]},
        {
            "a": StorageEndpoints([1.0, energy["a"]], [1.0], [0.0]),
            "b": StorageEndpoints([2.0, energy["b"]], [0.0], [1.0]),
        },
        name="analytic",
    )
    model.optimize()
    assert str(model.getStatus()) == "optimal"
    witness = plan.witness(model, model.getBestSol())
    assert pq_witness_violation(witness) < 1e-9
    replay = replay_pq_storage(witness, tolerance_mwh=1e-9)
    # Over one minute each sign occupies a triangle with area 1/4 MW·min.
    # The endpoint then holds for two minutes at 1 MW.
    expected = {
        "a": 1 + (2.25 * 0.9 - 0.25 / 0.75) / 60,
        "b": 2 + (0.25 * 0.8 - 2.25 / 0.9) / 60,
    }
    for key, value in expected.items():
        assert isclose(model.getVal(energy[key]), value, abs_tol=1e-9)
        assert replay[key].energy_mwh[-1] == pytest.approx(value, abs=1e-9)
        assert replay[key].throughput_mwh == pytest.approx(2.5 / 60, abs=1e-9)


def test_opposing_svg_changes_do_not_cancel_in_the_shared_ramp_budget():
    devices = MultiDeviceModel(
        resources=tuple(
            TubeResource(
                resource_id=key,
                bus="same-bus",
                kind="svg",
                p=Interval(low=0, high=0),
                q=Interval(low=-1, high=1),
                s_mva=1,
                alpha_p=1,
                ramp_p_mw=0,
            )
            for key in ("a", "b")
        ),
        storages=(),
        context_id="analytic",
        alpha_q=1,
        aggregate_q_ramp_mvar=0.9,
        step_minutes=1,
    )
    inputs = PQPlanningInput(
        version=JOINT_PQ_MODEL,
        devices=devices,
        initial=MultiDeviceState(
            p_mw=(0, 0),
            q_mvar=(0, 0),
            storage_energy_mwh={},
        ),
        planning_steps=1,
        planning_minutes=1,
        transition_minutes=1,
        p_ceiling_mw=((0, 0),) * 2,
        polygon_sides=16,
        reserve_fraction=0.1,
    )
    model = Model("independent-svg")
    model.hideOutput()
    bind_joint_pq(
        model,
        inputs,
        {"a": [0.0], "b": [0.0]},
        {"a": [0.6], "b": [-0.6]},
        {},
        name="analytic",
    )
    model.optimize()
    assert str(model.getStatus()) == "infeasible"
