"""Agreement checks on continuous native sample clocks, with station import positive."""

from datetime import datetime, timezone

import pytest

from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    DailyPowerFactorLine,
    SampledExchangeMonitor,
)
from oilfield_energy.modules.power_flow.contracts import ACPointObservation, ExchangeBounds
from oilfield_energy.modules.power_flow.contracts_daily_pf import ParallelCircuitMeter
from tests.support.ac_envelope import network


def test_rates_keep_cross_minute_pairs_and_separate_window_lengths():
    bounds = ExchangeBounds(
        window_seconds=1, minimum_import_mw=0, maximum_import_mw=5,
        rise_mw_per_min=3, fall_mw_per_min=4, source="test",
    )
    short = SampledExchangeMonitor(4, 2, 1, bounds)
    with pytest.raises(ValueError, match="agreement"):
        SampledExchangeMonitor(4, 2, 60, bounds)
    long = SampledExchangeMonitor(4, 2, 60, bounds.model_copy(update={"window_seconds": 60}))
    for monitor in (short, long):
        monitor.record(4, (1.0,) * 60)
        assert monitor.result().status == "incomplete"
        with pytest.raises(ValueError):
            monitor.record(6, (4.0,) * 60)
        monitor.record(5, (4.0,) * 60)
    assert short.result().rise_mw_per_min == 180
    assert short.result().pairs == 119 and short.result().violating_samples == 1
    assert short.result().first_violation_second == 300
    assert short.result().status == "violated"
    assert long.result().pairs == 60 and long.result().rise_mw_per_min == 3
    assert long.result().status == "passed"


def test_line_exchange_preserves_meter_direction_and_does_not_invent_limits():
    point = ACPointObservation(
        voltage_pu=(1.0, 1.0), sending_mva=(1.0,), receiving_mva=(0.9,),
        pcc_p_mw=1, pcc_q_mvar=0, sending_p_mw=(1,), receiving_p_mw=(0.9,),
        sending_q_mvar=(0,), receiving_q_mvar=(0,),
    )
    meter = DailyPowerFactorLine(branch_id="tie", label="station", station_bus="0")
    line = SampledExchangeMonitor(0, 1, 1)
    pcc = SampledExchangeMonitor(0, 1, 1)
    daily = DailyLineMeter(
        (meter,), network(), ("tie",), datetime(2026, 1, 1, tzinfo=timezone.utc), 1,
        exchange={"tie": (line,), None: (pcc,)},
    )
    with pytest.raises(ValueError, match="one-second"):
        daily.record(0, [(point, 1 / 60)])
    assert pcc.result().samples == line.result().samples == 0
    daily.record(0, [(point, 1 / 3600)] * 60)
    assert line.result().minimum_import_mw == -1 and pcc.result().minimum_import_mw == 1
    assert line.result().status == pcc.result().status == "unrated"


def test_negative_ramp_and_export_detected_without_cancelling_import():
    bounds = ExchangeBounds(
        window_seconds=1, minimum_import_mw=0, maximum_import_mw=2,
        rise_mw_per_min=600, fall_mw_per_min=30, source="test",
    )
    meter = SampledExchangeMonitor(0, 1, 1, bounds)
    meter.record(0, (1.0,) * 30 + (-0.2,) * 30)
    assert meter.result().violating_samples == 30
    assert meter.result().fall_end_second == meter.result().first_violation_second == 30
    assert meter.result().fall_mw_per_min == 72


def test_open_line_and_shared_monitors_are_rejected_before_any_observation():
    meter = SampledExchangeMonitor(0, 1, 1)
    line = DailyPowerFactorLine(branch_id="open", label="station", station_bus="1")
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="active terminals"):
        DailyLineMeter((line,), network(), ("tie",), start, 1, exchange={"open": (meter,)})
    with pytest.raises(ValueError, match="distinct"):
        DailyLineMeter((line,), network(), ("tie",), start, 1, exchange={None: (meter, meter)})


def test_parallel_terminal_uses_its_fraction_and_rolls_back_invalid_minute():
    point = ACPointObservation(
        voltage_pu=(1.0, 1.0), sending_mva=(1.0,), receiving_mva=(0.9,),
        pcc_p_mw=1, pcc_q_mvar=0, sending_p_mw=(1,), receiving_p_mw=(0.9,),
        sending_q_mvar=(0,), receiving_q_mvar=(0,),
    )
    line = DailyPowerFactorLine(
        branch_id="part", label="station", station_bus="1",
        parallel_meter=ParallelCircuitMeter(equivalent_branch_id="tie", power_fraction=0.25),
    )
    monitor = SampledExchangeMonitor(0, 1, 1)
    pcc = SampledExchangeMonitor(0, 1, 1)
    daily = DailyLineMeter(
        (line,), network(), ("tie",), datetime(2026, 1, 1, tzinfo=timezone.utc), 1,
        exchange={"part": (monitor,), None: (pcc,)},
    )
    with pytest.raises(ValueError, match="contiguous"):
        daily.record(0, [(point.model_copy(update={"pcc_p_mw": float("nan")}), 1 / 3600)] * 60)
    assert monitor.result().samples == pcc.result().samples == 0
    daily.record(0, [(point, 1 / 3600)] * 60)
    assert monitor.result().maximum_import_mw == 0.225
