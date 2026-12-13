"""Exact subinterval integration on the existing linear device trajectory."""

from fractions import Fraction as F
from functools import lru_cache
from math import isfinite, nextafter
from typing import cast

from ..contracts_device import (
    DeviceModel,
    DeviceState,
    MultiDeviceState,
    TubeCommand,
    TubeState,
)
from ..contracts_energy import StorageEnergyParameters
from ..contracts_sampling import (
    DevicePathSample,
    DevicePathTrace,
    DeviceSample,
    DeviceTrace,
    MultiDevicePathRefinement,
    MultiDevicePathSample,
    MultiDevicePathTrace,
    PathRefinement,
    StoragePathEvidence,
)
from .device_response import execute_tube_command, storage_integrals
from .storage_energy import linear_storage_energy, linear_storage_extrema


def storage_values(
    state: DeviceState, axis: dict[str, tuple[int, StorageEnergyParameters]]
) -> dict[str, float]:
    if isinstance(state, MultiDeviceState):
        return state.storage_energy_mwh
    (key,) = axis
    return {key: state.energy_mwh}


def make_sample(
    initial: DeviceState,
    time: F,
    p: tuple[F, ...],
    q: tuple[F, ...],
    energy: dict[str, F],
) -> DeviceSample:
    power = {"p_mw": tuple(map(float, p)), "q_mvar": tuple(map(float, q))}
    if isinstance(initial, TubeState):
        (value,) = energy.values()
        return DevicePathSample(
            elapsed_seconds=float(time),
            state=TubeState(**power, energy_mwh=float(value)),
        )
    return MultiDevicePathSample(
        elapsed_seconds=float(time),
        state=MultiDeviceState(
            **power,
            storage_energy_mwh={key: float(value) for key, value in energy.items()},
        ),
    )


def _linear_axis(first: tuple[float, ...], last: tuple[float, ...]) -> tuple[tuple[F, F], ...]:
    return tuple(
        (start, F(end) - start) for start, end in zip(map(F, first), last, strict=True)
    )


def _interpolate_axis(axis: tuple[tuple[F, F], ...], fraction: F) -> tuple[F, ...]:
    return tuple(start + fraction * change if change else start for start, change in axis)


def interpolate(
    first: tuple[float, ...], last: tuple[float, ...], fraction: F
) -> tuple[F, ...]:
    return _interpolate_axis(_linear_axis(first, last), fraction)


def _clock(model: DeviceModel, step_seconds: float) -> tuple[F, F, int]:
    if (
        isinstance(step_seconds, bool)
        or not isfinite(step_seconds)
        or step_seconds <= 0
    ):
        raise ValueError("sampling step must be finite and positive")
    duration, step = F(model.step_minutes) * 60, F(str(step_seconds))
    count = -(-duration // step)
    if count > 100_000:
        raise ValueError("sampling exceeds 100000 intervals per control cycle")
    return duration, step, count


@lru_cache(maxsize=4096)
def _power_at(start: float, end: float, fraction: F) -> float:
    origin = F(start)
    return float(origin + fraction * (F(end) - origin))


_PowerSample = tuple[tuple[float, ...], tuple[float, ...]]


def sample_device_power(
    model: DeviceModel,
    initial: DeviceState,
    command: TubeCommand,
    *,
    step_seconds: float,
) -> tuple[DeviceState, tuple[_PowerSample, ...]]:
    """Return the checked endpoint and left P/Q samples for objective evaluation.

    The transition still checks internal energy extrema and the full device
    capability. Only scalar interpolation is shared across candidate actions.
    Use sample_device_path for the complete per-sample storage trace.
    """
    duration, step, count = _clock(model, step_seconds)
    endpoint = execute_tube_command(model, initial, command)
    active = tuple(zip(initial.p_mw, endpoint.p_mw, strict=True))
    reactive = tuple(zip(initial.q_mvar, endpoint.q_mvar, strict=True))
    samples: list[_PowerSample] = []
    for k in range(count):
        fraction = k * step / duration
        samples.append((
            tuple(_power_at(a, b, fraction) for a, b in active),
            tuple(_power_at(a, b, fraction) for a, b in reactive),
        ))
    return endpoint, tuple(samples)


def sample_device_path(
    model: DeviceModel,
    initial: DeviceState,
    command: TubeCommand,
    *,
    step_seconds: float = 1.0,
) -> DeviceTrace:
    """Integrate the actual linear path without reapplying endpoint lag at substeps."""
    duration, step, count = _clock(model, step_seconds)
    endpoint = execute_tube_command(model, initial, command)
    axis = storage_integrals(model)
    starts = storage_values(initial, axis)
    ends = storage_values(endpoint, axis)
    energy = {key: F(value) for key, value in starts.items()}
    active_axis = _linear_axis(initial.p_mw, endpoint.p_mw)
    reactive_axis = _linear_axis(initial.q_mvar, endpoint.q_mvar)
    initial_p = tuple(start for start, _ in active_axis)
    initial_q = tuple(start for start, _ in reactive_axis)
    samples = [
        make_sample(
            initial,
            F(0),
            initial_p,
            initial_q,
            energy,
        )
    ]
    previous_time, previous_p = F(0), initial_p
    for k in range(1, count + 1):
        time = min(k * step, duration)
        fraction = time / duration
        ps = _interpolate_axis(active_axis, fraction)
        qs = _interpolate_axis(reactive_axis, fraction)
        for key, (i, parameters) in axis.items():
            energy[key] += (
                linear_storage_energy(previous_p[i], ps[i], parameters)
                * (time - previous_time)
                / duration
            )
        samples.append(make_sample(initial, time, ps, qs, energy))
        previous_time, previous_p = time, ps
    samples[-1] = samples[-1].model_copy(update={"state": endpoint})
    evidence: dict[str, StoragePathEvidence] = {}
    for key, (i, parameters) in axis.items():
        a, b = F(initial.p_mw[i]), F(endpoint.p_mw[i])
        lo, hi = linear_storage_extrema(a, b, parameters)
        # An interior rational root can round onto an endpoint in binary64.
        crossing = (
            min(
                nextafter(float(duration), 0.0),
                max(nextafter(0.0, 1.0), float(-a * duration / (b - a))),
            )
            if a * b < 0
            else None
        )
        evidence[key] = StoragePathEvidence(
            minimum_energy_mwh=float(F(starts[key]) + lo),
            maximum_energy_mwh=float(F(starts[key]) + hi),
            zero_crossing_seconds=crossing,
            endpoint_energy_error_mwh=abs(float(energy[key]) - ends[key]),
        )
    # make_sample uses the same initial state representation for every sample.
    if isinstance(initial, MultiDeviceState):
        return MultiDevicePathTrace(
            step_seconds=step_seconds,
            duration_seconds=float(duration),
            samples=cast(tuple[MultiDevicePathSample, ...], tuple(samples)),
            storage=evidence,
        )
    (value,) = evidence.values()
    return DevicePathTrace(
        step_seconds=step_seconds,
        duration_seconds=float(duration),
        samples=cast(tuple[DevicePathSample, ...], tuple(samples)),
        minimum_energy_mwh=value.minimum_energy_mwh,
        maximum_energy_mwh=value.maximum_energy_mwh,
        zero_crossing_seconds=value.zero_crossing_seconds,
        endpoint_energy_error_mwh=value.endpoint_energy_error_mwh,
    )


def refine_device_path(
    model: DeviceModel,
    initial: DeviceState,
    command: TubeCommand,
    *,
    steps_seconds: tuple[float, ...] = (1.0, 0.5, 0.25),
) -> PathRefinement | MultiDevicePathRefinement:
    """Compare nested grids and accumulated energy against the analytic endpoint."""
    if len(steps_seconds) < 2:
        raise ValueError("refinement needs at least two nested grids")
    traces = tuple(
        sample_device_path(model, initial, command, step_seconds=h)
        for h in steps_seconds
    )
    return compare_paths(traces)


def compare_paths(
    traces: tuple[DeviceTrace, ...],
) -> PathRefinement | MultiDevicePathRefinement:
    """Compare shared clocks for either declared trajectory model."""
    if len(traces) < 2:
        raise ValueError("refinement needs at least two nested grids")
    pe = qe = ee = 0.0
    for coarse, fine in zip(traces, traces[1:]):
        ratio = F(str(coarse.step_seconds)) / F(str(fine.step_seconds))
        if ratio <= 1 or ratio.denominator != 1:
            raise ValueError("refinement grids must be strictly decreasing and nested")
        by_time = {s.elapsed_seconds: s.state for s in fine.samples}
        for sample in coarse.samples:
            other = by_time[sample.elapsed_seconds]
            pe = max(
                pe,
                max(
                    (
                        abs(x - y)
                        for x, y in zip(sample.state.p_mw, other.p_mw, strict=True)
                    ),
                    default=0.0,
                ),
            )
            qe = max(
                qe,
                max(
                    (
                        abs(x - y)
                        for x, y in zip(sample.state.q_mvar, other.q_mvar, strict=True)
                    ),
                    default=0.0,
                ),
            )
            if isinstance(sample.state, TubeState) and isinstance(other, TubeState):
                ee = max(ee, abs(sample.state.energy_mwh - other.energy_mwh))
            elif isinstance(sample.state, MultiDeviceState) and isinstance(
                other, MultiDeviceState
            ):
                a, b = sample.state.storage_energy_mwh, other.storage_energy_mwh
                if a.keys() != b.keys():
                    raise ValueError("refinement storage axes differ")
                ee = max(ee, max((abs(a[key] - b[key]) for key in a), default=0.0))
            else:
                raise ValueError("refinement storage representations differ")
    kind = (
        PathRefinement
        if isinstance(traces[0], DevicePathTrace)
        else MultiDevicePathRefinement
    )
    return kind.model_validate({
        "traces": traces,
        "maximum_common_power_error_mw": pe,
        "maximum_common_reactive_error_mvar": qe,
        "maximum_common_energy_error_mwh": ee,
    })
