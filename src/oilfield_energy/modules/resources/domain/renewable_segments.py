"""Held renewable commands on subdivisions of the one-minute response model."""

from fractions import Fraction
from functools import lru_cache
from math import isfinite
from struct import pack

from oilfield_energy.kernel.enclosures import lower, sqrt_bounds, upper

from ..contracts_device import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
    TubeResource,
)
from ..contracts_renewable_hold import (
    RENEWABLE_RESPONSE_TOLERANCE,
    RenewableHeldMinuteTrace,
    RenewableHoldSchedule,
)
from ..contracts_sampling import MultiDevicePathTrace
from .actuator_segments import (
    actuator_segment_model,
    sample_actuator_segment,
)
from .actuator_segments import (
    held_command_for_endpoint as held_command_for_endpoint,
)
from .actuator_segments import (
    subcycle_response_factor as subcycle_response_factor,
)
from .device_response import (
    certify_device_transition,
    point_box,
)


def _require_renewables(installed: MultiDeviceModel, axes: tuple[int, ...]) -> None:
    if any(
        type(i) is not int or not 0 <= i < len(installed.resources)
        or installed.resources[i].kind not in ("wind", "pv")
        for i in axes
    ):
        raise ValueError("renewable segment requires ordered, distinct renewable resource axes")


def renewable_segment_model(
    installed: MultiDeviceModel, axes: tuple[int, ...], seconds: int
) -> MultiDeviceModel:
    """Select renewable axes and scale lag and movement for a shorter command hold."""
    _require_renewables(installed, axes)
    return actuator_segment_model(installed, axes, seconds)


def active_power_limits_at_q(device: TubeResource, q: float) -> tuple[float, float]:
    return _active_limits(device.s_mva, device.p.low, device.p.high, device.q.low, device.q.high, device.q_over_p, q)


@lru_cache(maxsize=4096)
def _active_limits(
    rating: float, p_low: float, p_high: float, q_low: float, q_high: float, q_over_p: float | None, q: float,
) -> tuple[float, float]:
    apparent = Fraction(rating) ** 2 - Fraction(q) ** 2
    if apparent < 0 or not q_low <= q <= q_high:
        return 1.0, 0.0
    low = p_low
    if q_over_p:
        low = max(low, upper(abs(Fraction(q)) / Fraction(q_over_p)))
    elif q_over_p == 0 and q:
        return 1.0, 0.0
    return low, min(p_high, lower(sqrt_bounds(apparent)[0]))


def build_renewable_segment_commands(
    installed: MultiDeviceModel,
    axes: tuple[int, ...],
    seconds: tuple[int, ...],
    targets: tuple[MultiDeviceState, ...],
    *,
    certify_enclosure: bool = True,
) -> tuple[TubeCommand, ...]:
    """Invert the response at each knot and optionally verify its complete enclosure."""
    commands: list[TubeCommand] = []
    enclosure = point_box(targets[0]) if certify_enclosure else None
    settling = installed.settling_resolution
    for start, stop, before, after in zip(
        seconds[:-1], seconds[1:], targets[:-1], targets[1:], strict=True
    ):
        model = renewable_segment_model(installed, axes, stop - start)
        command = TubeCommand(
            p_mw=tuple(
                held_command_for_endpoint(
                    a, b, device.alpha_p, settling,
                    command_bounds=(device.p.low, device.p.high),
                )
                for a, b, device in zip(
                    before.p_mw, after.p_mw, model.resources, strict=True
                )
            ),
            q_mvar=tuple(
                held_command_for_endpoint(a, b, model.alpha_q, settling)
                for a, b in zip(before.q_mvar, after.q_mvar, strict=True)
            ),
        )
        commands.append(command)
        if enclosure is None:
            continue
        enclosure = certify_device_transition(model, enclosure, command).endpoint
        for intervals, powers in (
            (enclosure.p_mw, after.p_mw),
            (enclosure.q_mvar, after.q_mvar),
        ):
            if any(
                max(abs(interval.low - value), abs(interval.high - value))
                > RENEWABLE_RESPONSE_TOLERANCE
                for interval, value in zip(intervals, powers, strict=True)
            ):
                raise ValueError(
                    "subcycle response does not reproduce the correction target"
                )
    return tuple(commands)


def sample_renewable_segment(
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
    _require_renewables(installed, axes)
    return sample_actuator_segment(installed, axes, initial, command, seconds)


class RenewableHoldReplay:
    """Reuse identical certified segments during revisions of one held packet."""

    def __init__(self, installed: MultiDeviceModel) -> None:
        self._installed = installed
        self._segments: dict[tuple[tuple[int, ...], int, bytes], tuple[MultiDeviceState, ...]] = {}

    @property
    def installed(self) -> MultiDeviceModel:
        return self._installed

    def sample(
        self,
        axes: tuple[int, ...],
        initial: MultiDeviceState,
        command: TubeCommand,
        seconds: int,
    ) -> tuple[MultiDeviceState, ...]:
        if initial.storage_energy_mwh:
            raise ValueError("cached renewable segments require renewable-only initial states")
        # The segment state projects renewable axes only. Preserve signed zero in
        # the key as well as the binary64 values of the initial state and command.
        powers = (*initial.p_mw, *initial.q_mvar, *command.p_mw, *command.q_mvar)
        key = (axes, seconds, pack(f"!{len(powers)}d", *powers))
        if key not in self._segments:
            path = sample_renewable_segment(self._installed, axes, initial, command, seconds)
            if len(self._segments) == 128:
                del self._segments[next(iter(self._segments))]
            self._segments[key] = path
        return self._segments[key]


def replay_renewable_held_minute(
    installed: MultiDeviceModel,
    reference: MultiDevicePathTrace,
    observed_available_mw: tuple[tuple[float, ...], ...],
    schedule: RenewableHoldSchedule,
    offset_seconds: int,
    preceding_endpoint: MultiDeviceState | None,
    *,
    replay: RenewableHoldReplay | None = None,
) -> RenewableHeldMinuteTrace:
    """Rebuild a healthy minute, keeping all non-selected paths and stock identities."""
    if replay is not None and replay.installed is not installed:
        raise ValueError("cached renewable replay requires the original installed model")
    resource_count = len(installed.resources)
    if (
        offset_seconds not in (0, 60)
        or (offset_seconds > 0) != (preceding_endpoint is not None)
        or offset_seconds + 60 > schedule.seconds[-1]
        or reference.duration_seconds != 60
        or reference.step_seconds != 1
        or tuple(sample.elapsed_seconds for sample in reference.samples)
        != tuple(range(61))
        or any(
            len(sample.state.p_mw) != resource_count
            or len(sample.state.q_mvar) != resource_count
            for sample in reference.samples
        )
        or reference.interventions
        or len(observed_available_mw) != 61
        or any(
            len(values) != resource_count
            or any(not isfinite(value) or value < 0 for value in values)
            for values in observed_available_mw
        )
    ):
        raise ValueError(
            "renewable hold replay requires consecutive native minutes without reference clipping"
        )
    by_id = {resource.resource_id: i for i, resource in enumerate(installed.resources)}
    if not set(schedule.resource_ids).issubset(by_id):
        raise ValueError("renewable hold replay contains an unknown resource")
    axes = tuple(by_id[key] for key in schedule.resource_ids)
    samples = list(reference.samples)
    state = None
    if preceding_endpoint is not None:
        anchor = samples[0].state
        retained = set(range(len(installed.resources))) - set(axes)
        if (
            len(preceding_endpoint.p_mw) != len(installed.resources)
            or len(preceding_endpoint.q_mvar) != len(installed.resources)
            or preceding_endpoint.storage_energy_mwh != anchor.storage_energy_mwh
            or any(
                (preceding_endpoint.p_mw[i], preceding_endpoint.q_mvar[i])
                != (anchor.p_mw[i], anchor.q_mvar[i])
                for i in retained
            )
        ):
            raise ValueError(
                "renewable hold replay loses a retained device or storage state"
            )
        state = MultiDeviceState(
            p_mw=tuple(preceding_endpoint.p_mw[i] for i in axes),
            q_mvar=tuple(preceding_endpoint.q_mvar[i] for i in axes),
            storage_energy_mwh={},
        )
    for start, stop, command in zip(
        schedule.seconds[:-1], schedule.seconds[1:], schedule.commands, strict=True
    ):
        a, b = start - offset_seconds, stop - offset_seconds
        if b <= 0 or a >= 60:
            continue
        if not 0 <= a < b <= 60:
            raise ValueError("renewable hold crosses a minute boundary")
        if state is None:
            anchor = samples[a].state
            state = MultiDeviceState(
                p_mw=tuple(anchor.p_mw[i] for i in axes),
                q_mvar=tuple(anchor.q_mvar[i] for i in axes),
                storage_energy_mwh={},
            )
        path = (
            replay.sample(axes, state, command, b - a)
            if replay is not None
            else sample_renewable_segment(installed, axes, state, command, b - a)
        )
        for second, actual in enumerate(path, a):
            existing = samples[second]
            p, q = list(existing.state.p_mw), list(existing.state.q_mvar)
            for i, power, reactive in zip(
                axes, actual.p_mw, actual.q_mvar, strict=True
            ):
                p[i], q[i] = power, reactive
            samples[second] = existing.model_copy(
                update={
                    "state": existing.state.model_copy(
                        update={"p_mw": tuple(p), "q_mvar": tuple(q)}
                    )
                }
            )
        state = path[-1]
    renewables = tuple(
        i for i, r in enumerate(installed.resources) if r.kind in ("wind", "pv")
    )
    reactive_step = Fraction(installed.aggregate_q_ramp_mvar) / 60
    # Routine precision allowance for the differences of binary64 Mvar samples.
    reactive_roundoff = Fraction("1e-12")
    for index, sample in enumerate(samples):
        if any(
            not 0 <= sample.state.p_mw[i] <= observed_available_mw[index][i]
            for i in renewables
        ):
            raise ValueError(
                f"renewable command response exceeds observed availability at second {index}"
            )
        if index:
            previous = samples[index - 1].state
            movement = sum(
                (
                    abs(Fraction(a) - Fraction(b))
                    for a, b in zip(previous.q_mvar, sample.state.q_mvar, strict=True)
                    if a != b
                ),
                Fraction(0),
            )
            if movement > reactive_step + reactive_roundoff:
                raise ValueError(
                    f"renewable command response exceeds aggregate Q movement at second {index}"
                )
    if (
        offset_seconds + 60 == schedule.seconds[-1]
        and samples[-1].state != reference.samples[-1].state
    ):
        raise ValueError(
            "renewable hold packet did not restore the exact retained endpoint"
        )
    return RenewableHeldMinuteTrace(
        resource_ids=tuple(resource.resource_id for resource in installed.resources),
        samples=tuple(samples),
        storage=reference.storage,
    )
