# pyright: strict
"""Independent E7 reference integration, not used by production certificates.

Linear reproduction uses independent endpoint arithmetic and Simpson quadrature
split at storage power zero. Continuous ZOH uses coupled RK4 of power and energy,
with explicit lag/rate limits and command switching at the declared delay.
"""

from math import ceil, log

from ..contracts_device import TubeCommand, TubeDeviceModel, TubeState
from ..contracts_validation import ValidationObjectSettings, ValidationTrajectory


def validation_device_path(
    model: TubeDeviceModel,
    initial: TubeState,
    command: TubeCommand,
    settings: ValidationObjectSettings,
    *,
    previous_command: TubeCommand | None = None,
) -> ValidationTrajectory:
    n = len(model.resources)
    if any(
        len(a) != n
        for a in (initial.p_mw, initial.q_mvar, command.p_mw, command.q_mvar)
    ):
        raise ValueError("validation device axes differ")
    if settings.model == "independent-linear-v1" and (
        settings.time_constant_multiplier != 1
        or settings.command_delay_seconds != 0
        or settings.eta_charge is not None
        or settings.eta_discharge is not None
    ):
        raise ValueError("parameter mismatch belongs to the continuous object")
    duration = model.step_minutes * 60
    if settings.command_delay_seconds >= duration:
        raise ValueError("delay must be shorter than device interval")
    if settings.command_delay_seconds and previous_command is None:
        raise ValueError("delayed object requires the actual previous command")
    old = previous_command or command
    if len(old.p_mw) != n or len(old.q_mvar) != n:
        raise ValueError("previous command axes differ")
    eta_c, eta_d = (
        settings.eta_charge or model.eta_charge,
        settings.eta_discharge or model.eta_discharge,
    )
    storage = next(i for i, r in enumerate(model.resources) if r.kind == "storage")
    count = ceil(duration / settings.integration_seconds)
    grid = sorted(
        set(
            [duration * k / count for k in range(count + 1)]
            + [float(k) for k in range(ceil(duration))]
            + [settings.command_delay_seconds]
        )
    )
    if settings.model == "independent-linear-v1":
        p_end = tuple(
            (1 - r.alpha_p) * p + r.alpha_p * u
            for r, p, u in zip(model.resources, initial.p_mw, command.p_mw, strict=True)
        )
        p_end = tuple(
            u
            if abs(p - u)
            <= (
                min(1e-12, model.settling_resolution)
                if r.kind == "storage"
                else model.settling_resolution
            )
            else p
            for r, p, u in zip(model.resources, p_end, command.p_mw, strict=True)
        )
        q_end = tuple(
            (1 - model.alpha_q) * q + model.alpha_q * u
            for q, u in zip(initial.q_mvar, command.q_mvar, strict=True)
        )
        q_end = tuple(
            u if abs(q - u) <= model.settling_resolution else q
            for q, u in zip(q_end, command.q_mvar, strict=True)
        )
        p0, p1 = initial.p_mw[storage], p_end[storage]
        if p0 * p1 < 0:
            grid = sorted(set(grid + [duration * (-p0) / (p1 - p0)]))
        states = [initial]
        energy = initial.energy_mwh
        for left, right in zip(grid[:-1], grid[1:], strict=True):

            def flow(t: float) -> float:
                p = p0 + (p1 - p0) * t / duration
                return (-p / eta_d if p >= 0 else -p * eta_c) / 3600

            energy += (
                (right - left)
                * (flow(left) + 4 * flow((left + right) / 2) + flow(right))
                / 6
            )
            fraction = right / duration
            states.append(
                TubeState(
                    p_mw=tuple(
                        a + (b - a) * fraction
                        for a, b in zip(initial.p_mw, p_end, strict=True)
                    ),
                    q_mvar=tuple(
                        a + (b - a) * fraction
                        for a, b in zip(initial.q_mvar, q_end, strict=True)
                    ),
                    energy_mwh=energy,
                )
            )
        return ValidationTrajectory(
            settings=settings, seconds=tuple(grid), states=tuple(states)
        )
    tau_p = tuple(
        -duration / log(1 - r.alpha_p) * settings.time_constant_multiplier
        if r.alpha_p < 1
        else 0.0
        for r in model.resources
    )
    tau_q = (
        -duration / log(1 - model.alpha_q) * settings.time_constant_multiplier
        if model.alpha_q < 1
        else 0.0
    )
    if any(
        tau == 0 and (u != p or before != p)
        for tau, p, u, before in zip(
            tau_p, initial.p_mw, command.p_mw, old.p_mw, strict=True
        )
    ) or (
        tau_q == 0
        and (command.q_mvar != initial.q_mvar or old.q_mvar != initial.q_mvar)
    ):
        raise ValueError(
            "continuous lag object requires finite lag for changing channels"
        )
    value = (*initial.p_mw, *initial.q_mvar, initial.energy_mwh)
    states = [initial]
    for left, right in zip(grid[:-1], grid[1:], strict=True):
        target = old if left < settings.command_delay_seconds else command
        step = right - left

        def slope(y: tuple[float, ...]) -> tuple[float, ...]:
            # Instantaneous channels still obey the explicitly declared rate.
            dp = tuple(
                max(
                    -r.ramp_p_mw / duration,
                    min(r.ramp_p_mw / duration, (u - p) / (tau if tau else step)),
                )
                for r, p, u, tau in zip(
                    model.resources, y[:n], target.p_mw, tau_p, strict=True
                )
            )
            dq = tuple(
                (u - q) / (tau_q if tau_q else step)
                for q, u in zip(y[n : 2 * n], target.q_mvar, strict=True)
            )
            total = sum(abs(x) for x in dq)
            factor = (
                min(1.0, model.aggregate_q_ramp_mvar / duration / total)
                if total
                else 1.0
            )
            p = y[storage]
            return (
                *dp,
                *(q * factor for q in dq),
                (-p / eta_d if p >= 0 else -p * eta_c) / 3600,
            )

        k1 = slope(value)
        k2 = slope(tuple(y + step * k / 2 for y, k in zip(value, k1, strict=True)))
        k3 = slope(tuple(y + step * k / 2 for y, k in zip(value, k2, strict=True)))
        k4 = slope(tuple(y + step * k for y, k in zip(value, k3, strict=True)))
        value = tuple(
            y + step * (a + 2 * b + 2 * c + d) / 6
            for y, a, b, c, d in zip(value, k1, k2, k3, k4, strict=True)
        )
        states.append(
            TubeState(p_mw=value[:n], q_mvar=value[n : 2 * n], energy_mwh=value[-1])
        )
    return ValidationTrajectory(
        settings=settings, seconds=tuple(grid), states=tuple(states)
    )
