"""A station export lower bound is conditional on the active radial tree."""

from types import SimpleNamespace

import pytest

from experiments.optimization_goal.screen_meter_directions import screen
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.power_flow.contracts_daily_pf import (
    DailyPowerFactorLine,
    ParallelCircuitMeter,
)
from tests.support.ac_envelope import network


def _region(injection):
    def p(v):
        return PowerInterval(low=v, high=v)

    return SimpleNamespace(
        network=network(), region="sample",
        devices=SimpleNamespace(resources=[SimpleNamespace(resource_id="unit", bus="1", p=p(injection))]),
        forecasts=[SimpleNamespace(load_p_mw=[p(0), p(load)]) for load in (1, 2, 3)],
    )


def _meter(bus, key="branch"):
    return DailyPowerFactorLine(
        branch_id="one", label="meter", station_bus=bus,
        parallel_meter=ParallelCircuitMeter(equivalent_branch_id=key, power_fraction=0.5),
    )


def test_forced_export_counts_only_strictly_positive_net_demand_and_scales_share():
    row, = screen(_region(1), ("branch",), [_meter("0")])
    assert row["minimum_signed_station_to_line_mw"] == 0
    assert row["first_forced_minute"] == 1 and row["forced_export_minutes"] == 2
    assert row["forced_export_energy_lower_mwh"] == pytest.approx(1.5 / 60)
    row, = screen(_region(4), ("branch",), [_meter("0")])
    assert row["first_forced_minute"] is None and row["forced_export_minutes"] == 0


def test_reverse_meter_and_open_circuit_are_not_forced_exports():
    incoming, absent = screen(_region(0), ("branch",), [_meter("1"), _meter("0", "other")])
    assert incoming["connection"] == "root_receiving"
    assert absent["connection"] == "absent_from_active_tree"
    with pytest.raises(ValueError, match="terminal"):
        screen(_region(0), ("branch",), [_meter("invalid")])
