"""Analytic and heterogeneous DLR full-cycle examples, independent of AC scope."""

import pytest
from oilfield_energy.modules.dispatch.api import (
    dlr_packet,
    dlr_capacity,
    dlr_dispatch,
    dlr_recharge,
    dlr_request_feasible,
)
from oilfield_energy.modules.dispatch.contracts import DLRDevice
from oilfield_energy.modules.dispatch.contracts import DLRCycleRequest
from oilfield_energy.modules.dispatch.api import run_dlr_cycle


def test_single_battery_has_analytic_loss_and_recovery_time():
    devices = (
        DLRDevice(
            device_id="a",
            discharge_mw=2,
            charge_mw=1,
            extractable_mwh=4,
            round_trip_efficiency=0.8,
        ),
    )
    packet = dlr_packet(devices, 1)
    assert packet.truncation_hours == pytest.approx(0.5)
    assert packet.recharge_energy_mwh == pytest.approx(1.25)
    assert packet.minimum_recharge_hours == pytest.approx(1.25)
    assert dlr_capacity(devices, packet.virtual_energy_mwh, 1) == pytest.approx(0.5)
    assert dlr_request_feasible(packet, (2,), 0.5)
    assert not dlr_request_feasible(packet, (2.1,), 0.5)


def test_heterogeneous_fleet_preserves_known_terminal_distribution_and_recovers():
    devices = tuple(
        DLRDevice(
            device_id=str(i),
            discharge_mw=p,
            charge_mw=c,
            extractable_mwh=e,
            round_trip_efficiency=eta,
        )
        for i, (p, c, e, eta) in enumerate(
            ((2, 1, 1, 0.8), (1, 0.5, 3, 0.9), (3, 2, 6, 1))
        )
    )
    packet = dlr_packet(devices, 3)
    assert packet.truncation_hours == pytest.approx(0.5)
    request = (2.0, 4.0, 3.0, 3.0)
    assert dlr_request_feasible(packet, request, 0.25)
    energy = packet.virtual_energy_mwh
    for r in request:
        u, energy = dlr_dispatch(devices, energy, r, 0.25)
        assert sum(u) == pytest.approx(r, abs=1e-10)
        assert all(e >= -1e-12 for e in energy)
    assert energy == pytest.approx((0, 0, 0), abs=1e-10)
    recharge = dlr_recharge(packet, packet.recharge_power_mw)
    restored = tuple(
        -u * packet.minimum_recharge_hours * d.round_trip_efficiency
        for d, u in zip(devices, recharge, strict=True)
    )
    assert restored == pytest.approx(packet.virtual_energy_mwh)
    assert all(
        -u <= d.charge_mw + 1e-12 for d, u in zip(devices, recharge, strict=True)
    )
    with pytest.raises(ValueError, match="nonnegative"):
        dlr_request_feasible(packet, (1, -1), 0.25)


def test_summed_ratings_do_not_replace_heterogeneous_capacity_curve():
    devices = (
        DLRDevice(
            device_id="short",
            discharge_mw=10,
            charge_mw=10,
            extractable_mwh=0.1,
            round_trip_efficiency=1,
        ),
        DLRDevice(
            device_id="long",
            discharge_mw=1,
            charge_mw=1,
            extractable_mwh=10,
            round_trip_efficiency=1,
        ),
    )
    packet = dlr_packet(devices, 2)
    # Total power and energy both fit; high power cannot be sustained for this long.
    assert 5 <= 11 and 2 <= 10.1
    assert not dlr_request_feasible(packet, (5,), 0.4)


def test_full_cycle_records_return_and_rejected_discharge_without_hiding_failure():
    devices = (
        DLRDevice(
            device_id="a",
            discharge_mw=2,
            charge_mw=0.7,
            extractable_mwh=4,
            round_trip_efficiency=0.8,
        ),
    )
    result = run_dlr_cycle(
        DLRCycleRequest(
            devices=devices,
            reserved_mwh=1,
            discharge_requests_mw=(2,),
            discharge_step_hours=0.5,
        )
    )
    assert result.returned and result.complete_discharge
    assert result.recharge_hours == pytest.approx(1.25 / 0.7)
    assert result.steps[-1].remaining_extractable_mwh == pytest.approx((4,))
    assert result.steps[-1].duration_hours < 1 / 60
    failed = run_dlr_cycle(
        DLRCycleRequest(
            devices=devices,
            reserved_mwh=1,
            discharge_requests_mw=(4, 0),
            discharge_step_hours=0.25,
        )
    )
    assert not failed.returned and not failed.complete_discharge
    assert len(failed.steps) == 2 and not failed.steps[0].accepted
    assert failed.steps[0].reason and failed.maximum_power_error_mw == 4
    assert failed.steps[-1].remaining_extractable_mwh == pytest.approx((4,))
