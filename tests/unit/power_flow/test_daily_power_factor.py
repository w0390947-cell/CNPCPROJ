from datetime import datetime
from math import hypot

import pytest

from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    DailyPowerFactorLine,
    radial_point_observation,
)
from oilfield_energy.modules.power_flow.contracts import EnvelopeBranch
from tests.support.path_sampling import network


def setup_meter(start="2025-09-01T00:00:00+08:00"):
    grid = network().model_copy(
        update={
            "buses": ("head", "station"),
            "shunt_q_mvar": (0, 0),
            "branches": (
                EnvelopeBranch(parent=0, child=1, r_pu=0, x_pu=0, tap=1, rating_mva=10),
            ),
        }
    )
    lines = (
        DailyPowerFactorLine(branch_id="line", label="Line", station_bus="station"),
        DailyPowerFactorLine(branch_id="open", label="Open tie", station_bus="station"),
    )
    return grid, DailyLineMeter(
        lines, grid, ("line",), datetime.fromisoformat(start), 1440
    )


def test_daily_energy_uses_separate_directions_and_keeps_point_warnings():
    grid, meter = setup_meter()
    for minute, power in enumerate(
        [(2, 0)] * 1200 + [(1, 2)] * 120 + [(-0.5, -1)] * 120
    ):
        p, q = power
        meter.record(
            minute,
            [
                (
                    radial_point_observation(grid, (0, p), (0, q), branch_powers=True),
                    1 / 60,
                )
            ],
        )
    assessed, open_tie = meter.result().rows
    assert assessed.status == "passed" and assessed.warning_minutes == 240
    assert assessed.import_mwh == pytest.approx(42)
    assert assessed.export_mwh == pytest.approx(1)
    assert assessed.reactive_import_mvarh == pytest.approx(4)
    assert assessed.reactive_export_mvarh == pytest.approx(2)
    assert assessed.average_power_factor == pytest.approx(42 / hypot(42, 6))
    assert open_tie.status == "open" and open_tie.average_power_factor is None


def test_two_parallel_circuits_meter_their_share_of_both_flow_directions():
    grid, original = setup_meter()
    lines = tuple(
        DailyPowerFactorLine.model_validate({
            "branch_id": name, "label": name, "station_bus": "station",
            "parallel_meter": {"equivalent_branch_id": "bank", "power_fraction": share},
        })
        for name, share in (("first", 0.4), ("second", 0.6))
    )
    meter = DailyLineMeter(lines, grid, ("bank",), original.start, 1440)
    for minute, (p, q) in enumerate(((3, -1), (-1, 2))):
        flow = radial_point_observation(grid, (0, p), (0, q), branch_powers=True)
        meter.record(minute, [(flow, 1 / 60)])
    for row, share in zip(meter.result().rows, (0.4, 0.6), strict=True):
        assert row.energized and row.metered_minutes == 2
        assert row.import_mwh == pytest.approx(3 * share / 60)
        assert row.export_mwh == pytest.approx(share / 60)
        assert row.reactive_import_mvarh == pytest.approx(2 * share / 60)
        assert row.reactive_export_mvarh == pytest.approx(share / 60)


def test_meter_uses_the_selected_terminal_and_rejects_an_unrelated_bus():
    grid, original = setup_meter()
    sending = DailyPowerFactorLine(branch_id="line", label="Line", station_bus="head")
    meter = DailyLineMeter((sending,), grid, ("line",), original.start, 1440)
    flow = radial_point_observation(grid, (0, 2), (0, 1), branch_powers=True)
    meter.record(0, [(flow, 1 / 60)])
    row = meter.result().rows[0]
    assert row.import_mwh == 0
    assert row.export_mwh == pytest.approx(2 / 60)
    assert row.reactive_export_mvarh == pytest.approx(1 / 60)

    unrelated = sending.model_copy(update={"station_bus": "another_station"})
    with pytest.raises(ValueError, match="not a terminal"):
        DailyLineMeter((unrelated,), grid, ("line",), original.start, 1440)


@pytest.mark.parametrize(
    "p,q,status,pf",
    [(0, 1, "violated", 0), (0, 0, "no_exchange", None), (-1, 0, "no_import", None)],
)
def test_daily_boundary_and_zero_import(p, q, status, pf):
    grid, meter = setup_meter()
    flow = radial_point_observation(grid, (0, p), (0, q), branch_powers=True)
    for minute in range(1440):
        meter.record(minute, [(flow, 1 / 60)])
    row = meter.result().rows[0]
    assert row.status == status and row.average_power_factor == pf

    _, partial = setup_meter("2025-09-01T00:01:00+08:00")
    for minute in range(1440):
        partial.record(minute, [(flow, 1 / 60)])
    assert [
        (r.metered_minutes, r.status) for r in partial.result().rows if r.energized
    ] == [
        (1439, "incomplete"),
        (1, "incomplete"),
    ]
