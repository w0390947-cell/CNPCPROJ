from dataclasses import replace

import pytest

from oilfield_energy.modules.dispatch.adapters.interval_scip import solve_intervals
from oilfield_energy.modules.dispatch.contracts import (
    IntervalDispatchInput,
    IntervalRenewable,
    IntervalStorage,
    PURCHASE_ENERGY_TOLERANCE_MWH,
)


def study():
    return IntervalDispatchInput(
        buses=("pcc",), pcc="pcc", base_mva=10, branches=(), renewables=(),
        storage=(IntervalStorage("pcs", "pcc", 1, 0, 1, 0, .9, .9, terminal_mwh=0),),
        p_load_mw=((1,), (1,)), q_load_mvar=((0,), (0,)), purchase_price=(100, 1000),
        step_minutes=15, min_voltage_pu=.95, max_voltage_pu=1.05, pcc_max_mw=5,
        min_power_factor=.9, storage_throughput_price=0, solver_seconds=5,
    )


def test_cheap_grid_charging_cannot_displace_lower_purchased_energy():
    inputs = study()
    cost = solve_intervals(inputs)
    primary = solve_intervals(replace(inputs, minimize_purchased_energy=True))
    assert cost.storage_charge_mw["pcs"][0] == pytest.approx(1)
    assert cost.objective_cny < primary.objective_cny
    assert primary.objective_mwh == pytest.approx(.5)
    assert primary.storage_charge_mw["pcs"] == pytest.approx((0, 0), abs=1e-6)
    assert primary.objective_lower_bound_cny is None
    assert primary.objective_lower_bound_mwh == pytest.approx(.5)

    limit = primary.objective_mwh + PURCHASE_ENERGY_TOLERANCE_MWH
    secondary = solve_intervals(replace(inputs, purchase_energy_limit_mwh=limit))
    assert secondary.objective_mwh <= limit + 1e-8
    assert secondary.objective_cny > cost.objective_cny


def test_surplus_renewables_are_stored_for_later_demand():
    inputs = replace(
        study(),
        renewables=(IntervalRenewable("pv", "pcc", (2, 0)),),
        p_load_mw=((.5,), (1,)),
        minimize_purchased_energy=True,
    )
    result = solve_intervals(inputs)
    assert result.pcc_p_mw == pytest.approx((0, .19), abs=1e-6)
    assert result.wind_pv_mw["pv"] == pytest.approx((1.5, 0))
    assert result.storage_charge_mw["pcs"] == pytest.approx((1, 0))
    assert result.storage_discharge_mw["pcs"] == pytest.approx((0, .81))
    assert result.storage_energy_mwh["pcs"] == pytest.approx((.225, 0))
    assert result.objective_mwh == pytest.approx(.0475)
