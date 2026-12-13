"""Check uncertainty and evidence gaps without assigning an unobserved trip time."""

import json

import pytest

from experiments.optimization_goal.grid_response_evidence import Event, audit, screen


def event(**changes):
    record = dict(
        event_id="synthetic",
        connection="public_10kV",
        voltage_ppm=(1_350_000, 1_350_000),
        onset_us=(0, 0),
        disconnection_us=(199_000, 200_000),
        sustained=True,
        synchronized=True,
        initially_connected=True,
    )
    return Event.model_validate(record | changes)


@pytest.mark.parametrize(
    "v,d,status",
    [
        (1_100_000, 100_000, "not_exercised"),
        (1_100_001, 2_000_000, "within_window"),
        (1_349_999, 2_000_001, "late"),
        (1_350_000, 200_000, "within_window"),
        (1_350_000, 200_001, "late"),
    ],
)
def test_threshold_edges(v, d, status):
    assert (
        screen(event(voltage_ppm=(v, v), disconnection_us=(d, d)))["status"] == status
    )


def test_one_second_samples_cannot_resolve_subsecond_response():
    coarse = event(disconnection_us=(0, 1_000_000))
    assert screen(coarse)["status"] == "indeterminate"
    assert (
        screen(
            event(
                voltage_ppm=(1_349_990, 1_350_010), disconnection_us=(300_000, 310_000)
            )
        )["status"]
        == "indeterminate"
    )
    assert screen(event(onset_us=(0, 201_000)))["status"] == "uncertain_sequence"
    assert (
        screen(event(voltage_ppm=(1_100_000, 1_110_000)))["status"] == "uncertain_onset"
    )


def test_missing_or_wrong_scope_never_counts_as_pass():
    assert screen(event(connection="private_10kV"))["status"] == "outside_screen_scope"
    assert screen(event(sustained=False))["status"] == "unverified_event"
    assert screen(event(synchronized=False))["status"] == "unverified_event"
    assert screen(event(disconnection_us=None))["status"] == "no_confirmed_response"
    assert (
        screen(event(disconnection_us=None, connected_through_us=210_000))["status"]
        == "late"
    )
    with pytest.raises(ValueError):
        screen(event(disconnection_us=(300_000, 200_000)))
    with pytest.raises(ValueError):
        audit(json.dumps([event().model_dump()] * 2).encode())
