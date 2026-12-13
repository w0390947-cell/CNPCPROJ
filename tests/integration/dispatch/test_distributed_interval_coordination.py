"""Check distributed dispatch against separate and centralized SCIP solves."""

from collections.abc import Callable
from dataclasses import replace
from math import hypot, sqrt

import pytest

from oilfield_energy.modules.dispatch.adapters.interval_scip import solve_intervals
from oilfield_energy.modules.dispatch.contracts import (
    ClusterIntervalDispatchInput,
    ClusterIntervalDispatchSolution,
    ClusterIntervalObjective,
    IntervalBranch,
    IntervalDispatchInput,
    IntervalNoSolution,
    IntervalRenewable,
    IntervalStorage,
    IntervalSvg,
)
from oilfield_energy.modules.dispatch.scip import (
    solve_cluster_intervals,
    solve_distributed_cluster_intervals,
)


def test_three_regions_share_import_capacity_without_mixing_storage_trajectories():
    region = IntervalDispatchInput(
        buses=("pcc",),
        pcc="pcc",
        base_mva=10,
        branches=(),
        storage=(IntervalStorage("pcs", "pcc", 1, 0, 0.25, 0, 1, 1, terminal_mwh=0),),
        renewables=(),
        p_load_mw=((2,), (2,)),
        q_load_mvar=((0.4,), (0.4,)),
        purchase_price=(5, 95),
        step_minutes=15,
        min_voltage_pu=0.95,
        max_voltage_pu=1.05,
        pcc_max_mw=5,
        min_power_factor=0.9,
        storage_throughput_price=0,
        solver_seconds=5,
    )
    regions = (
        ("a", region),
        ("b", replace(region, purchase_price=(5, 55))),
        ("c", replace(region, purchase_price=(5, 15))),
    )
    request = ClusterIntervalDispatchInput(
        regions=regions,
        pcc_max_mw=7.5,
        min_power_factor=0.9,
        solver_seconds=15,
    )
    unconstrained = sum(solve_intervals(case).pcc_p_mw[0] for _, case in regions)
    central = solve_cluster_intervals(request)
    result = solve_distributed_cluster_intervals(request)
    assert unconstrained == pytest.approx(9)
    assert result.status == "distributed_feasible"
    assert result.relative_gap == float("inf")
    assert result.objective_cny == pytest.approx(central.objective_cny, abs=1e-5)
    assert tuple(result.regions) == ("a", "b", "c")
    for slot in range(2):
        p = sum(offer.pcc_p_mw[slot] for offer in result.regions.values())
        q = sum(offer.pcc_q_mvar[slot] for offer in result.regions.values())
        assert p <= 7.5 + 1e-8 and p / hypot(p, q) >= 0.9
    for name, charge in (("a", 1), ("b", 0.5), ("c", 0)):
        row = result.regions[name]
        assert row.storage_charge_mw["pcs"] == pytest.approx((charge, 0), abs=1e-8)
        assert row.storage_discharge_mw["pcs"] == pytest.approx((0, charge), abs=1e-8)
        assert row.storage_energy_mwh["pcs"] == pytest.approx((charge / 4, 0), abs=1e-8)

    # Each region has a local plan. The pool cannot cover both intervals of import
    # below the total load while preserving the initial and terminal inventory.
    with pytest.raises(IntervalNoSolution, match="coordination_unresolved"):
        solve_distributed_cluster_intervals(replace(request, pcc_max_mw=5.5))


def test_voltage_budget_changes_loss_dispatch_across_three_regional_subproblems():
    region = IntervalDispatchInput(
        buses=("pcc", "load"),
        pcc="pcc",
        base_mva=10,
        branches=(IntervalBranch("pcc", "load", 0.05, 0.1, 1, 10),),
        storage=(),
        renewables=(),
        p_load_mw=((0, 2),),
        q_load_mvar=((0, 0),),
        purchase_price=(100,),
        step_minutes=15,
        min_voltage_pu=0.95,
        max_voltage_pu=1.05,
        pcc_max_mw=10,
        min_power_factor=0.8,
        storage_throughput_price=0,
        solver_seconds=5,
        svgs=(IntervalSvg("svg", "load", -2, 2, 2),),
    )
    request = ClusterIntervalDispatchInput(
        regions=tuple((name, region) for name in ("a", "b", "c")),
        pcc_max_mw=20,
        min_power_factor=0.8,
        solver_seconds=15,
        objective=ClusterIntervalObjective("loss"),
    )
    unbounded = solve_distributed_cluster_intervals(request)
    result = solve_distributed_cluster_intervals(
        replace(request, objective=ClusterIntervalObjective("loss", 0.005)),
    )
    assert result.status == "distributed_feasible"
    assert result.objective_cny > unbounded.objective_cny
    compensation = sum(
        offer.resource_q_mvar["svg"][0] for offer in result.regions.values()
    )
    assert compensation > 1.5


@pytest.mark.parametrize(
    "solve", (solve_cluster_intervals, solve_distributed_cluster_intervals)
)
@pytest.mark.parametrize("resistance_pu", (0.0, 0.05))
def test_receiving_limit_stops_feeder_export_amid_positive_total_import(
    solve: Callable[[ClusterIntervalDispatchInput], ClusterIntervalDispatchSolution],
    resistance_pu: float,
) -> None:
    solar_feeder = IntervalBranch("pcc", "solar", resistance_pu, 0, 1, 5)
    region = IntervalDispatchInput(
        buses=("pcc", "solar", "load"),
        pcc="pcc",
        base_mva=10,
        branches=(solar_feeder, IntervalBranch("pcc", "load", 0, 0, 1, 5)),
        storage=(),
        renewables=(IntervalRenewable("pv", "solar", (1.5,)),),
        p_load_mw=((0, 1, 2),),
        q_load_mvar=((0, 0, 0),),
        purchase_price=(100,),
        step_minutes=15,
        min_voltage_pu=0.95,
        max_voltage_pu=1.05,
        pcc_max_mw=5,
        min_power_factor=0.9,
        storage_throughput_price=0,
        solver_seconds=5,
    )
    limited = replace(
        region,
        branches=(replace(solar_feeder, minimum_receiving_mw=0.2), region.branches[1]),
    )
    request = ClusterIntervalDispatchInput(
        regions=(("a", region), ("b", limited)),
        pcc_max_mw=10,
        min_power_factor=0.9,
        solver_seconds=10,
    )
    result = solve(request)
    for name, expected_receiving_mw in (("a", -0.5), ("b", 0.2)):
        offer = result.regions[name]
        assert 1 - offer.wind_pv_mw["pv"][0] == pytest.approx(
            expected_receiving_mw, abs=1e-6
        )
        # The upstream terminal satisfies P_receive = P_send - R * P_send² / Sbase.
        ratio = resistance_pu / region.base_mva
        sending_mw = (
            2
            * expected_receiving_mw
            / (1 + sqrt(1 - 4 * ratio * expected_receiving_mw))
        )
        assert offer.pcc_p_mw[0] == pytest.approx(2 + sending_mw, abs=1e-6)


@pytest.mark.parametrize("minimum", (-0.001, 5.001, float("nan")))
def test_receiving_limit_rejects_invalid_branch_input(minimum: float) -> None:
    with pytest.raises(ValueError, match="branch receiving minimum"):
        IntervalBranch("pcc", "solar", 0, 0, 1, 5, minimum_receiving_mw=minimum)


@pytest.mark.parametrize("solve", (solve_cluster_intervals, solve_distributed_cluster_intervals))
@pytest.mark.parametrize("available", (0.0, 1.5, 1.51))
def test_parent_import_planning_accounts_for_line_loss(solve, available):
    # At 0.5 MW delivered at the parent the child must supply an extra 0.00125 MW of loss.
    region = IntervalDispatchInput(
        buses=("pcc", "solar", "load"), pcc="pcc", base_mva=10,
        branches=(
            IntervalBranch("pcc", "solar", 0.05, 0, 1, 5, minimum_parent_import_mw=0.5),
            IntervalBranch("pcc", "load", 0, 0, 1, 5),
        ),
        storage=(), renewables=(IntervalRenewable("pv", "solar", (available,)),),
        p_load_mw=((0, 1, 2),), q_load_mvar=((0, 0, 0),), purchase_price=(100,),
        step_minutes=15, min_voltage_pu=0.95, max_voltage_pu=1.05,
        pcc_max_mw=5, min_power_factor=0.9, storage_throughput_price=0, solver_seconds=5,
    )
    request = ClusterIntervalDispatchInput(
        regions=(("a", region), ("b", region)), pcc_max_mw=10,
        min_power_factor=0.9, solver_seconds=10,
    )
    if available <= 1.5:
        with pytest.raises(IntervalNoSolution):
            solve(request)
    else:
        result = solve(request)
        for offer in result.regions.values():
            assert offer.wind_pv_mw["pv"][0] >= 1.50125 - 1e-6
            assert offer.pcc_p_mw[0] <= 1.5 + 1e-6


@pytest.mark.parametrize("minimum", (-0.1, 5.001, float("nan"), float("inf")))
def test_parent_import_planning_rejects_bad_limits_and_conflicting_terminals(minimum):
    with pytest.raises(ValueError, match="parent import minimum"):
        IntervalBranch("pcc", "solar", 0, 0, 1, 5, minimum_parent_import_mw=minimum)
    with pytest.raises(ValueError, match="single import terminal"):
        IntervalBranch("pcc", "solar", 0, 0, 1, 5, minimum_receiving_mw=0, minimum_parent_import_mw=0)
