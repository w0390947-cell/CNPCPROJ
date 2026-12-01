"""Independent physical-energy balances for both unidirectional DLR cycles."""

import pytest
from oilfield_energy.modules.dispatch.api import (
    run_directional_cycle,
    directional_packet,
    dlr_packet,
    dlr_dispatch,
)
from oilfield_energy.modules.dispatch.contracts import (
    DLRStorage,
    DLRDevice,
    DirectionalCycleRequest,
)


def devices():
    return tuple(
        DLRStorage(
            device_id=str(i),
            initial_mwh=e,
            minimum_mwh=0,
            maximum_mwh=6,
            discharge_mw=p,
            charge_mw=c,
            eta_charge=ec,
            eta_discharge=ed,
        )
        for i, (e, p, c, ec, ed) in enumerate(
            ((1.2, 1, 0.6, 0.8, 0.9), (2, 2, 0.8, 0.9, 0.95), (3, 1.5, 1.2, 0.95, 0.85))
        )
    )


@pytest.mark.parametrize("direction", ("discharge", "charge"))
def test_three_heterogeneous_devices_cycle_recovers_physical_initial_energy(direction):
    request = DirectionalCycleRequest(
        direction=direction,
        devices=devices(),
        reserved_mwh=0.5,
        request_magnitudes_mw=(1.0, 2.0, 1.0, 2.0),
        step_hours=1 / 12,
    )
    result = run_directional_cycle(request)
    assert result.complete_tracking and result.returned
    assert result.physical_energy_mwh[-1] == pytest.approx(
        tuple(d.initial_mwh for d in devices())
    )
    for energies in result.physical_energy_mwh:
        assert all(
            d.minimum_mwh - 1e-12 <= e <= d.maximum_mwh + 1e-12
            for d, e in zip(devices(), energies)
        )
    expected = tuple(
        e / (d.eta_charge * d.eta_discharge)
        if direction == "discharge"
        else e * d.eta_charge * d.eta_discharge
        for e, d in zip(result.packet.virtual_input_energy_mwh, devices())
    )
    assert result.packet.recovery_external_energy_mwh == pytest.approx(expected)
    assert sum(expected) > 0.5 if direction == "discharge" else sum(expected) < 0.5
    assert all(
        abs(p) <= d.charge_mw + 1e-12
        if direction == "discharge"
        else abs(p) <= d.discharge_mw + 1e-12
        for p, d in zip(result.recovery_power_mw, devices())
    )


def test_forward_coordinate_mapping_agrees_with_unchanged_original_mechanism():
    original = tuple(
        DLRDevice(
            device_id=d.device_id,
            discharge_mw=d.discharge_mw,
            charge_mw=d.charge_mw,
            extractable_mwh=(d.initial_mwh - d.minimum_mwh) * d.eta_discharge,
            round_trip_efficiency=d.eta_charge * d.eta_discharge,
        )
        for d in devices()
    )
    old = dlr_packet(original, 0.5)
    new = directional_packet(devices(), "discharge", 0.5)
    assert new.virtual_input_energy_mwh == old.virtual_energy_mwh
    assert sum(new.recovery_external_energy_mwh) == old.recharge_energy_mwh
    assert new.minimum_recovery_hours == old.minimum_recharge_hours
    result = run_directional_cycle(
        DirectionalCycleRequest(
            direction="discharge",
            devices=devices(),
            reserved_mwh=0.5,
            request_magnitudes_mw=(1, 2, 1, 2),
            step_hours=1 / 12,
        )
    )
    remaining = old.virtual_energy_mwh
    for magnitude, power in zip((1, 2, 1, 2), result.call_power_mw):
        reference, remaining = dlr_dispatch(original, remaining, magnitude, 1 / 12)
        assert power == reference


def test_reverse_uses_charge_headroom_and_keeps_failure():
    ds = tuple(d.model_copy(update={"initial_mwh": d.minimum_mwh}) for d in devices())
    assert directional_packet(ds, "charge", 0.5).reserved_mwh == 0.5
    with pytest.raises(ValueError, match="capability"):
        directional_packet(ds, "discharge", 0.5)
    result = run_directional_cycle(
        DirectionalCycleRequest(
            direction="charge",
            devices=devices(),
            reserved_mwh=0.5,
            request_magnitudes_mw=(30,),
            step_hours=1 / 60,
        )
    )
    assert not result.complete_tracking and not result.returned
    assert result.failure_reason
    assert result.recovery_power_mw == ()
