"""Refine integration on a fixed second-forcing path, without changing its clock."""

from fractions import Fraction as F
from math import isfinite

from ..contracts_device import DeviceModel, DeviceState, TubeCommand
from ..contracts_sampling import (
    DeviceTrace,
    MultiDevicePathRefinement,
    MultiDevicePathTrace,
    PathRefinement,
)
from .availability_response import execute_available_path
from .device_response import storage_integrals
from .path_sampling import compare_paths, interpolate, make_sample, storage_values
from .storage_energy import linear_storage_energy


def refine_available_path(
    model: DeviceModel,
    initial: DeviceState,
    command: TubeCommand,
    available_mw: tuple[tuple[float, ...], ...],
    *,
    forcing_step_seconds: int = 1,
    steps_seconds: tuple[float, ...] = (1.0, 0.5, 0.25),
) -> PathRefinement | MultiDevicePathRefinement:
    """Keep availability knots and held commands fixed across finer grids."""
    original = execute_available_path(
        model, initial, command, available_mw, step_seconds=forcing_step_seconds
    )
    axis = storage_integrals(model)
    starts = storage_values(initial, axis)
    ends = storage_values(original.samples[-1].state, axis)
    traces: list[DeviceTrace] = []
    for step in steps_seconds:
        if isinstance(step, bool) or not isfinite(step) or not 0 < step <= 1:
            raise ValueError("availability refinement requires steps in (0,1]")
        h = F(str(step))
        subdivisions = forcing_step_seconds / h
        if subdivisions.denominator != 1 or 60 / h > 100000:
            raise ValueError(
                "refinement must divide the forcing interval and have at most 100000 intervals"
            )
        samples = [original.samples[0]]
        energy = {key: F(value) for key, value in starts.items()}
        previous = tuple(map(F, initial.p_mw))
        for k in range(1, int(60 / h) + 1):
            t = k * h
            position = t / forcing_step_seconds
            i = min(int(position), len(original.samples) - 2)
            f = position - i
            a, b = original.samples[i].state, original.samples[i + 1].state
            p = interpolate(a.p_mw, b.p_mw, f)
            q = interpolate(a.q_mvar, b.q_mvar, f)
            for key, (j, parameters) in axis.items():
                energy[key] += (
                    linear_storage_energy(previous[j], p[j], parameters) * h / 60
                )
            # Preserve authoritative forcing knots and report the independent integration residual.
            samples.append(
                original.samples[int(position)]
                if position.denominator == 1
                else make_sample(initial, t, p, q, energy)
            )
            previous = p
        errors = {key: abs(float(value) - ends[key]) for key, value in energy.items()}
        update: dict[str, object] = {"step_seconds": step, "samples": tuple(samples)}
        if isinstance(original, MultiDevicePathTrace):
            update["storage"] = {
                key: entry.model_copy(update={"endpoint_energy_error_mwh": errors[key]})
                for key, entry in original.storage.items()
            }
        else:
            (error,) = errors.values()
            update["endpoint_energy_error_mwh"] = error
        traces.append(original.model_copy(update=update))
    return compare_paths(tuple(traces))
