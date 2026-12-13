"""Subminute response and inverse for wind, PV and reactive compensators."""

from fractions import Fraction
from math import expm1, inf, log1p, nextafter

from ..contracts_device import MultiDeviceModel, MultiDeviceState, TubeCommand
from .device_response import device_response, execute_tube_command
from .path_sampling import interpolate


def subcycle_response_factor(alpha: float, seconds: int) -> float:
    """Rescale a one-minute response factor for a held command of known duration."""
    if not 0 < alpha <= 1 or type(seconds) is not int or not 1 <= seconds <= 60:
        raise ValueError(
            "renewable segment requires a minute response factor and 1–60 seconds"
        )
    # A full hold must reproduce the installed endpoint bit for bit.
    if seconds == 60:
        return alpha
    return 1.0 if alpha == 1 else -expm1(log1p(-alpha) * seconds / 60)


def actuator_segment_model(
    installed: MultiDeviceModel, axes: tuple[int, ...], seconds: int
) -> MultiDeviceModel:
    """Select non-storage axes and scale lag and movement for a shorter command hold."""
    if (
        installed.step_minutes != 1
        or type(seconds) is not int
        or not 1 <= seconds <= 60
    ):
        raise ValueError("renewable segment duration must be within one control minute")
    if (
        not axes
        or len(set(axes)) != len(axes)
        or any(
            type(i) is not int or not 0 <= i < len(installed.resources) for i in axes
        )
        or any(installed.resources[i].kind not in ("wind", "pv", "svg") for i in axes)
    ):
        raise ValueError(
            "renewable segment requires ordered, distinct non-storage resource axes"
        )
    return installed.model_copy(
        update={
            "resources": tuple(
                row.model_copy(
                    update={
                        "alpha_p": subcycle_response_factor(row.alpha_p, seconds),
                        "ramp_p_mw": row.ramp_p_mw
                        if seconds == 60
                        else row.ramp_p_mw * seconds / 60,
                    }
                )
                for row in (installed.resources[i] for i in axes)
            ),
            "storages": (),
            "step_minutes": seconds / 60,
            "alpha_q": subcycle_response_factor(installed.alpha_q, seconds),
            "aggregate_q_ramp_mvar": (
                installed.aggregate_q_ramp_mvar
                if seconds == 60
                else installed.aggregate_q_ramp_mvar * seconds / 60
            ),
        }
    )


def held_command_for_endpoint(
    start: float,
    stop: float,
    alpha: float,
    settling: float,
    *,
    command_bounds: tuple[float, float] | None = None,
) -> float:
    opening, target = Fraction(start), Fraction(stop)
    command = (
        stop
        if device_response(opening, stop, alpha, settling) == target
        else float(opening + (target - opening) / Fraction(alpha))
    )
    if command_bounds is not None:
        low, high = command_bounds
        # Binary64 endpoint rounding can put the inverse just beyond a closed
        # limit. Use the legal boundary only if it reaches the identical endpoint.
        legal = min(high, max(low, command))
        if (
            legal != command
            and float(device_response(opening, legal, alpha, settling)) == stop
        ):
            return legal
    return command


def sample_actuator_segment(
    installed: MultiDeviceModel,
    axes: tuple[int, ...],
    initial: MultiDeviceState,
    command: TubeCommand,
    seconds: int,
) -> tuple[MultiDeviceState, ...]:
    """Certify a held command and sample its affine response on an integer-second clock.

    Initial state and command use the selected resource axes. The result contains
    both endpoints, has no storage entries, and grants no execution permission.
    """
    model = actuator_segment_model(installed, axes, seconds)
    if initial.storage_energy_mwh:
        raise ValueError("an actuator segment cannot carry storage energy")
    endpoint = execute_tube_command(model, initial, command)
    if not isinstance(endpoint, MultiDeviceState):
        raise ValueError("actuator segment lost the multi-device state representation")
    return (
        initial,
        *(
            MultiDeviceState(
                p_mw=tuple(
                    map(float, interpolate(initial.p_mw, endpoint.p_mw, fraction))
                ),
                q_mvar=tuple(
                    map(float, interpolate(initial.q_mvar, endpoint.q_mvar, fraction))
                ),
                storage_energy_mwh={},
            )
            for fraction in (Fraction(t, seconds) for t in range(1, seconds))
        ),
        endpoint,
    )


def _inverse(
    start: float,
    stop: float,
    alpha: float,
    resolution: float,
    low: float,
    high: float,
    exact: bool,
) -> float:
    candidate = held_command_for_endpoint(
        start, stop, alpha, resolution, command_bounds=(low, high)
    )
    if not exact:
        return candidate
    # Only accept a representable command that produces the identical binary64
    # endpoint. The settling branch can also reproduce the target directly.
    for value in (
        candidate,
        nextafter(candidate, -inf),
        nextafter(candidate, inf),
        stop,
    ):
        if (
            low <= value <= high
            and float(device_response(Fraction(start), value, alpha, resolution))
            == stop
        ):
            return value
    raise ValueError("cannot reproduce exact actuator endpoint")


def command_for_actuator_segment(
    installed: MultiDeviceModel,
    axes: tuple[int, ...],
    seconds: int,
    initial: MultiDeviceState,
    target: MultiDeviceState,
    *,
    exact: bool = True,
) -> tuple[MultiDeviceState, TubeCommand]:
    """Invert a held segment and check the actual endpoint with the device model.

    Inputs and outputs use the selected axis order. For non-exact requests the
    achieved state is authoritative. The caller must still check site-wide Q
    movement, renewable availability, AC constraints and any following holds.
    """
    model = actuator_segment_model(installed, axes, seconds)
    if initial.storage_energy_mwh or target.storage_energy_mwh:
        raise ValueError("an actuator segment cannot change or carry storage energy")
    resolution = model.settling_resolution
    command = TubeCommand(
        p_mw=tuple(
            _inverse(a, b, r.alpha_p, resolution, r.p.low, r.p.high, exact)
            for a, b, r in zip(initial.p_mw, target.p_mw, model.resources, strict=True)
        ),
        q_mvar=tuple(
            _inverse(a, b, model.alpha_q, resolution, r.q.low, r.q.high, exact)
            for a, b, r in zip(
                initial.q_mvar, target.q_mvar, model.resources, strict=True
            )
        ),
    )
    endpoint = execute_tube_command(model, initial, command)
    if not isinstance(endpoint, MultiDeviceState):
        raise ValueError("actuator segment lost the multi-device state representation")
    if exact and endpoint != target:
        raise ValueError("actuator command did not restore the exact endpoint")
    return endpoint, command
