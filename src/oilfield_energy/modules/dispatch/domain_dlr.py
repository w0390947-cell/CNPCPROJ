# pyright: strict
"""Evans et al., IEEE TSG 2022: equations (5), (10), (14), (15).

Unidirectional discharge followed by recharge, no network or response dynamics.
Original mechanisms and units are documented in docs/modeling/Paper_Capabilities.md.
"""

from math import isfinite

from .contracts_dlr import DLRDevice, DLRPacket


def dlr_packet(devices: tuple[DLRDevice, ...], reserved_mwh: float) -> DLRPacket:
    if (
        not devices
        or not isfinite(reserved_mwh)
        or not 0 <= reserved_mwh <= sum(d.extractable_mwh for d in devices)
    ):
        raise ValueError("reserved energy outside fleet capability")
    lo, hi = 0.0, max(d.extractable_mwh / d.discharge_mw for d in devices)
    for _ in range(80):
        mid = (lo + hi) / 2
        if (
            sum(min(d.extractable_mwh, d.discharge_mw * mid) for d in devices)
            < reserved_mwh
        ):
            lo = mid
        else:
            hi = mid
    x = 0.0 if reserved_mwh == 0 else (lo + hi) / 2
    virtual = tuple(min(d.extractable_mwh, d.discharge_mw * x) for d in devices)
    recharge = tuple(
        e / d.round_trip_efficiency for d, e in zip(devices, virtual, strict=True)
    )
    duration = max(e / d.charge_mw for d, e in zip(devices, recharge, strict=True))
    return DLRPacket(
        devices=devices,
        reserved_mwh=reserved_mwh,
        truncation_hours=x,
        virtual_energy_mwh=virtual,
        recharge_energy_mwh=sum(recharge),
        minimum_recharge_hours=duration,
        recharge_power_mw=sum(recharge) / duration if duration else 0.0,
    )


def dlr_capacity(
    devices: tuple[DLRDevice, ...], energy_mwh: tuple[float, ...], threshold_mw: float
) -> float:
    """E-p transform of the fleet's worst-case discharge; exact piecewise integration."""
    _check_state(devices, energy_mwh)
    if not isfinite(threshold_mw) or threshold_mw < 0:
        raise ValueError("nonnegative finite power threshold required")
    times = tuple(e / d.discharge_mw for d, e in zip(devices, energy_mwh, strict=True))
    total, previous = 0.0, 0.0
    for boundary in sorted(set(times)):
        power = sum(
            d.discharge_mw for d, t in zip(devices, times, strict=True) if t > previous
        )
        total += max(0.0, power - threshold_mw) * (boundary - previous)
        previous = boundary
    return total


def dlr_request_feasible(
    packet: DLRPacket, requests_mw: tuple[float, ...], step_hours: float
) -> bool:
    if (
        not requests_mw
        or not isfinite(step_hours)
        or step_hours <= 0
        or any(not isfinite(p) or p < 0 for p in requests_mw)
    ):
        raise ValueError(
            "DLR original supports nonnegative discharge then separate recharge"
        )
    times = tuple(
        e / d.discharge_mw
        for d, e in zip(packet.devices, packet.virtual_energy_mwh, strict=True)
    )
    knots = (
        set(requests_mw)
        | {0.0}
        | {
            sum(
                d.discharge_mw
                for d, t in zip(packet.devices, times, strict=True)
                if t > b
            )
            for b in (0.0, *times)
        }
    )
    return all(
        sum(max(p - threshold, 0.0) for p in requests_mw) * step_hours
        <= dlr_capacity(packet.devices, packet.virtual_energy_mwh, threshold) + 1e-10
        for threshold in knots
    )


def _check_state(devices: tuple[DLRDevice, ...], energy_mwh: tuple[float, ...]) -> None:
    if (
        not devices
        or len(devices) != len(energy_mwh)
        or any(
            not isfinite(e) or e < 0 or e > d.extractable_mwh + 1e-10
            for d, e in zip(devices, energy_mwh, strict=True)
        )
    ):
        raise ValueError("invalid extractable-energy state")


def dlr_dispatch(
    devices: tuple[DLRDevice, ...],
    energy_mwh: tuple[float, ...],
    request_mw: float,
    step_hours: float,
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Causal discrete longest-time-to-go policy; future requests are not arguments."""
    _check_state(devices, energy_mwh)
    if (
        not isfinite(step_hours)
        or step_hours <= 0
        or not isfinite(request_mw)
        or request_mw < 0
    ):
        raise ValueError("invalid DLR step/request")
    capacity = sum(
        min(d.discharge_mw, e / step_hours)
        for d, e in zip(devices, energy_mwh, strict=True)
    )
    if request_mw > capacity + 1e-10:
        raise ValueError("request infeasible in integrator model")
    times = tuple(e / d.discharge_mw for d, e in zip(devices, energy_mwh, strict=True))
    lo, hi = 0.0, max(times)
    for _ in range(80):
        z = (lo + hi) / 2
        power = sum(
            d.discharge_mw * max(0.0, min(1.0, (t - z) / step_hours))
            for d, t in zip(devices, times, strict=True)
        )
        if power > request_mw:
            lo = z
        else:
            hi = z
    z = (lo + hi) / 2
    command = tuple(
        d.discharge_mw * max(0.0, min(1.0, (t - z) / step_hours))
        for d, t in zip(devices, times, strict=True)
    )
    after = tuple(e - u * step_hours for e, u in zip(energy_mwh, command, strict=True))
    return command, after


def dlr_recharge(packet: DLRPacket, request_mw: float) -> tuple[float, ...]:
    """Broadcast proportional recovery for an exactly depleted reserved packet.

    The caller must enforce cumulative recharge energy <= packet energy; this
    stateless allocation does not claim feasibility after partial reservation use.
    """
    if (
        not isfinite(request_mw)
        or not 0 <= request_mw <= packet.recharge_power_mw + 1e-10
    ):
        raise ValueError("recharge request outside virtual battery rating")
    if packet.recharge_energy_mwh == 0:
        return (0.0,) * len(packet.devices)
    return tuple(
        -request_mw * e / d.round_trip_efficiency / packet.recharge_energy_mwh
        for d, e in zip(packet.devices, packet.virtual_energy_mwh, strict=True)
    )
