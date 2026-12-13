# pyright: strict
"""Full reserved-packet DLR reproduction, with causal dispatch and explicit failure."""

from math import ceil

from .contracts_dlr import DLRCycleRequest, DLRCycleResult, DLRCycleStep
from .domain_dlr import dlr_dispatch, dlr_packet, dlr_recharge


def run_dlr_cycle(request: DLRCycleRequest) -> DLRCycleResult:
    packet = dlr_packet(request.devices, request.reserved_mwh)
    virtual = packet.virtual_energy_mwh
    unused = tuple(
        d.extractable_mwh - e for d, e in zip(request.devices, virtual, strict=True)
    )
    steps: list[DLRCycleStep] = []
    elapsed, error = 0.0, 0.0
    accepted = True
    for demand in request.discharge_requests_mw:
        reason = ""
        try:
            power, following = dlr_dispatch(
                request.devices, virtual, demand, request.discharge_step_hours
            )
            virtual = following
        except ValueError as exc:
            # Refusal is explicit. The integrator holds its state at zero output.
            power = (0.0,) * len(virtual)
            reason = str(exc)
            accepted = False
        error = max(error, abs(sum(power) - demand))
        steps.append(
            DLRCycleStep(
                stage="discharge",
                start_hours=elapsed,
                duration_hours=request.discharge_step_hours,
                requested_mw=demand,
                delivered_mw=power,
                remaining_extractable_mwh=tuple(
                    a + b for a, b in zip(unused, virtual, strict=True)
                ),
                accepted=not reason,
                reason=reason,
            )
        )
        elapsed += request.discharge_step_hours
    full = accepted and max(abs(e) for e in virtual) <= 1e-9 and error <= 1e-9
    if not full:
        return DLRCycleResult(
            packet=packet,
            steps=tuple(steps),
            complete_discharge=False,
            returned=False,
            maximum_power_error_mw=error,
        )
    physical = steps[-1].remaining_extractable_mwh
    # Last partial step ends exactly at the advertised recovery time.
    count = ceil(packet.minimum_recharge_hours / request.recharge_step_hours)
    power = dlr_recharge(packet, packet.recharge_power_mw)
    for i in range(count):
        duration = min(
            request.recharge_step_hours,
            packet.minimum_recharge_hours - i * request.recharge_step_hours,
        )
        physical = tuple(
            e - u * duration * d.round_trip_efficiency
            for e, u, d in zip(physical, power, request.devices, strict=True)
        )
        steps.append(
            DLRCycleStep(
                stage="recharge",
                start_hours=elapsed,
                duration_hours=duration,
                requested_mw=-packet.recharge_power_mw,
                delivered_mw=power,
                remaining_extractable_mwh=physical,
                accepted=True,
            )
        )
        elapsed += duration
    return_error = max(
        abs(e - d.extractable_mwh)
        for e, d in zip(physical, request.devices, strict=True)
    )
    return DLRCycleResult(
        packet=packet,
        steps=tuple(steps),
        complete_discharge=True,
        returned=return_error <= 1e-9,
        maximum_power_error_mw=error,
        maximum_return_energy_error_mwh=return_error,
        recharge_hours=packet.minimum_recharge_hours,
    )
