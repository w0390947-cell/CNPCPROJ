"""Construct a storage return with one power setpoint and a limited approach."""

from fractions import Fraction as F

from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.resources.api import (
    active_settling_resolution,
    device_response,
    linear_storage_energy,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    StorageEnergyParameters,
    TubeCommand,
    TubeResource,
)


def held_energy_return_commands(
    model: MultiDeviceModel,
    state: MultiDeviceState,
    commands: tuple[TubeCommand, ...],
    targets_mwh: dict[str, Interval],
    *,
    brake_at_boundary: frozenset[str] = frozenset(),
    interpolate_setpoint: bool = False,
) -> tuple[TubeCommand, ...]:
    """Balance terminal energy with a held PCS setpoint, allowing a ramp into it.

    Named storage may be scheduled to stop at the boundary. Its commands must
    still pass the robust device, energy, network and continuation checks.
    """
    parameters = {storage.resource_id: storage for storage in model.storages}
    if not brake_at_boundary <= targets_mwh.keys() <= parameters.keys():
        raise ValueError("held energy targets require installed storage IDs")
    active_paths: dict[int, tuple[float, ...]] = {}
    for i, resource in enumerate(model.resources):
        key = resource.resource_id
        if key not in targets_mwh or not commands:
            continue
        storage = parameters[key]
        energy = StorageEnergyParameters(
            model.step_minutes, storage.eta_charge, storage.eta_discharge
        )
        band = targets_mwh[key]
        change = (F(band.low) + F(band.high)) / 2 - F(state.storage_energy_mwh[key])
        active_paths[i] = _storage_path(
            resource,
            state.p_mw[i],
            energy,
            active_settling_resolution(model, resource),
            len(commands),
            change,
            brake_at_boundary=key in brake_at_boundary,
            interpolate_setpoint=interpolate_setpoint,
        )
    return tuple(
        command.model_copy(
            update={
                "p_mw": tuple(
                    active_paths[i][minute] if i in active_paths else value
                    for i, value in enumerate(command.p_mw)
                )
            }
        )
        for minute, command in enumerate(commands)
    )


def _storage_path(
    resource: TubeResource,
    initial_mw: float,
    parameters: StorageEnergyParameters,
    resolution: float,
    minutes: int,
    target_change_mwh: F,
    *,
    brake_at_boundary: bool,
    interpolate_setpoint: bool = False,
) -> tuple[float, ...]:
    alpha = resource.alpha_p
    # Leave the same small construction margin as the ordinary command projection.
    radius = 0.98 * resource.ramp_p_mw / alpha
    reachable = (
        _backward_stop_limits(resource, radius * alpha, minutes) if brake_at_boundary else ()
    )
    if reachable and not reachable[minutes][0] <= initial_mw <= reachable[minutes][1]:
        raise ValueError(f"held energy return cannot reach zero for {resource.resource_id}")

    def project(setpoint: float) -> tuple[F, tuple[float, ...]]:
        power = initial_mw
        energy = F(0)
        commands: list[float] = []
        for minute in range(minutes):
            low, high = max(resource.p.low, power - radius), min(resource.p.high, power + radius)
            if reachable:
                stop_low, stop_high = reachable[minutes - minute - 1]
                residual = (1 - alpha) * power
                low = max(low, (stop_low - residual) / alpha)
                high = min(high, (stop_high - residual) / alpha)
                # Inverting the last ramp can leave a binary64 residue at zero.
                if low > high and low - high <= resolution:
                    low = high
                if low > high:
                    raise ValueError(
                        f"held energy return lost its braking interval for {resource.resource_id}"
                    )
            command = min(high, max(low, setpoint))
            endpoint = float(device_response(F(power), command, alpha, resolution))
            gain = linear_storage_energy(F(power), F(endpoint), parameters)
            if endpoint == power and not reachable:
                remaining = minutes - minute
                return energy + remaining * gain, tuple(commands) + (command,) * remaining
            energy += gain
            power = endpoint
            commands.append(command)
        return energy, tuple(commands)

    # Use the sign of the terminal error to choose a candidate setpoint.
    low, high = resource.p.low, resource.p.high
    if interpolate_setpoint and not reachable:
        # On an unsaturated segment energy is nearly affine in the setpoint.
        # Keep the original bisection for plateaus, limits and slow convergence.
        left, right = low, high
        a = project(left)[0] - target_change_mwh
        b = project(right)[0] - target_change_mwh
        for _ in range(8):
            if not a > 0 > b:
                break
            trial = left + (right - left) * float(a / (a - b))
            if not left < trial < right:
                break
            change, path = project(trial)
            residual = change - target_change_mwh
            # Construction only. Admission still verifies the whole path and
            # the original deadline interval with outward rounding.
            if abs(residual) <= F(1, 10**14):
                return path
            if residual > 0:
                left, a = trial, residual
            else:
                right, b = trial, residual
    for _ in range(55):
        middle = (low + high) / 2
        if middle in (low, high):
            break
        if project(middle)[0] > target_change_mwh:
            low = middle
        else:
            high = middle
    return project((low + high) / 2)[1]


def _backward_stop_limits(
    resource: TubeResource,
    movement_mw: float,
    minutes: int,
) -> tuple[tuple[float, float], ...]:
    """Invert lag and ramp to keep zero reachable at the deadline."""
    alpha = resource.alpha_p
    reach = [(0.0, 0.0)]
    for _ in range(minutes):
        low, high = reach[-1]
        new_low = max(resource.p.low, low - movement_mw)
        new_high = min(resource.p.high, high + movement_mw)
        if alpha < 1:
            new_low = max(new_low, (low - alpha * resource.p.high) / (1 - alpha))
            new_high = min(new_high, (high - alpha * resource.p.low) / (1 - alpha))
        reach.append((new_low, new_high))
    return tuple(reach)
