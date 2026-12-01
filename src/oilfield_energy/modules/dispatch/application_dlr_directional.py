"""Evans II.E coordinate symmetry; reverse recovery uses eta, not 1/eta."""

from .contracts_dlr import DLRDevice
from .contracts_dlr_directional import (
    DLRStorage,
    Direction,
    DirectionalPacket,
    DirectionalCycleRequest,
    DirectionalCycleResult,
)
from .domain_dlr import dlr_packet, dlr_dispatch


def directional_devices(
    devices: tuple[DLRStorage, ...], direction: Direction
) -> tuple[DLRDevice, ...]:
    return tuple(
        DLRDevice(
            device_id=d.device_id,
            discharge_mw=d.discharge_mw if direction == "discharge" else d.charge_mw,
            charge_mw=d.charge_mw if direction == "discharge" else d.discharge_mw,
            extractable_mwh=(d.initial_mwh - d.minimum_mwh) * d.eta_discharge
            if direction == "discharge"
            else (d.maximum_mwh - d.initial_mwh) / d.eta_charge,
            round_trip_efficiency=1.0,
        )
        for d in devices
    )


def directional_packet(
    devices: tuple[DLRStorage, ...], direction: Direction, reserved_mwh: float
) -> DirectionalPacket:
    axes = directional_devices(devices, direction)
    core = dlr_packet(axes, reserved_mwh)
    recovery = tuple(
        e / (d.eta_charge * d.eta_discharge)
        if direction == "discharge"
        else e * d.eta_charge * d.eta_discharge
        for d, e in zip(devices, core.virtual_energy_mwh, strict=True)
    )
    duration = max(
        e / d.charge_mw if direction == "discharge" else e / d.discharge_mw
        for d, e in zip(devices, recovery, strict=True)
    )
    return DirectionalPacket(
        direction=direction,
        devices=devices,
        reserved_mwh=reserved_mwh,
        virtual_input_energy_mwh=core.virtual_energy_mwh,
        recovery_external_energy_mwh=recovery,
        minimum_recovery_hours=duration,
    )


def directional_dispatch(
    packet: DirectionalPacket,
    remaining: tuple[float, ...],
    magnitude: float,
    hours: float,
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    power, after = dlr_dispatch(
        directional_devices(packet.devices, packet.direction),
        remaining,
        magnitude,
        hours,
    )
    return tuple(p if packet.direction == "discharge" else -p for p in power), after


def run_directional_cycle(request: DirectionalCycleRequest) -> DirectionalCycleResult:
    packet = directional_packet(
        request.devices, request.direction, request.reserved_mwh
    )
    remaining = packet.virtual_input_energy_mwh
    energy = tuple(d.initial_mwh for d in packet.devices)
    states = [energy]
    powers: list[tuple[float, ...]] = []
    reason = ""
    for magnitude in request.request_magnitudes_mw:
        try:
            power, remaining = directional_dispatch(
                packet, remaining, magnitude, request.step_hours
            )
        except ValueError as exc:
            power = (0.0,) * len(energy)
            reason = str(exc)
        energy = tuple(
            e
            + request.step_hours
            * (-p / d.eta_discharge if p >= 0 else -p * d.eta_charge)
            for d, e, p in zip(packet.devices, energy, power, strict=True)
        )
        states.append(energy)
        powers.append(power)
    full = not reason and max(abs(e) for e in remaining) <= 1e-9
    recovery = (
        tuple(
            (-1 if request.direction == "discharge" else 1)
            * e
            / packet.minimum_recovery_hours
            for e in packet.recovery_external_energy_mwh
        )
        if full
        else ()
    )
    if full:
        energy = tuple(
            e
            + packet.minimum_recovery_hours
            * (-p / d.eta_discharge if p >= 0 else -p * d.eta_charge)
            for d, e, p in zip(packet.devices, energy, recovery, strict=True)
        )
        states.append(energy)
    return DirectionalCycleResult(
        packet=packet,
        call_power_mw=tuple(powers),
        physical_energy_mwh=tuple(states),
        recovery_power_mw=recovery,
        complete_tracking=full,
        returned=full
        and all(
            abs(e - d.initial_mwh) <= 1e-9
            for d, e in zip(packet.devices, energy, strict=True)
        ),
        failure_reason=reason,
    )
