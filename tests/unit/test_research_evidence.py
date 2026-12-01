"""Offline evidence checks retain the clock, units and renewable capacity."""

import pytest

from tools.verify_research_evidence import expected_profile


@pytest.mark.parametrize(
    "quantity,kind", [("pv_available", "pv_surge"), ("wind_available", "wind_surge")]
)
def test_historical_hourly_upload_with_overlapping_events_preserves_interval_values(quantity, kind):
    area = {
        "region_id": "SC",
        "resources": [{"resource_id": "pv1", "bus_id": "leaf", "p_max_mw": 1}],
        "interval_minutes": 15,
        "intervals": 4,
        "start": "2026-09-15T09:00:00+08:00",
    }
    curve = {
        "filename": "pv.csv",
        "target": "pv1",
        "quantity": quantity,
        "unit": "kW",
        "step_minutes": 60,
        "csv": "minute,value\n0,750",
    }
    surge = {
        "target": "SC",
        "event_type": kind,
        "start": 555,
        "end": 585,
        "magnitude": 2,
    }
    events = [
        surge,
        {**surge, "start": 570, "magnitude": 0.5},
        {**surge, "target": "YA_B"},
    ]
    assert expected_profile(curve, area, events) == ("leaf", [0.75, 1, 0.5, 0.75])
