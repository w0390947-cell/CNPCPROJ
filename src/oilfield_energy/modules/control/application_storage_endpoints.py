"""Translate planned PCS endpoints through the shared actuator and energy law."""

from collections.abc import Mapping
from math import isclose, isfinite

from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.resources.api import (
    active_settling_resolution,
    certify_device_transition,
    held_command_for_endpoint,
    point_box,
    propagate_device_command,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)

from .application_held_energy_return import held_energy_return_commands
from .contracts_storage_endpoints import StorageEndpointFailure, StorageEndpointTracking

_RAMP_ROUNDOFF_MARGIN = 1e-8
_ENDPOINT_TOLERANCE_MW = 1e-6
_INVENTORY_TOLERANCE_MWH = 1e-8


def track_storage_active_endpoints(
    fleet: MultiDeviceModel,
    opening: MultiDeviceState,
    targets: Mapping[str, tuple[float, ...]],
    terminal_mwh: Mapping[str, float],
    recovery_minutes: int,
) -> StorageEndpointTracking:
    """Use certified device transitions and restore the original terminal inventory."""
    axes = tuple(
        i for i, resource in enumerate(fleet.resources) if resource.kind == "storage"
    )
    resources = tuple(fleet.resources[i] for i in axes)
    keys = tuple(resource.resource_id for resource in resources)
    if not keys or set(keys) != set(targets) or set(keys) != set(terminal_mwh):
        raise ValueError("endpoint schedule must cover the installed storage IDs")
    if (
        len(opening.p_mw) != len(fleet.resources)
        or len(opening.q_mvar) != len(fleet.resources)
        or set(opening.storage_energy_mwh) != set(keys)
    ):
        raise ValueError(
            "initial state must cover the installed device and storage axes"
        )
    rows = tuple(zip(*(targets[key] for key in keys), strict=True))
    if not 1 <= recovery_minutes <= len(rows) or any(
        not isfinite(power) for row in rows for power in row
    ):
        raise ValueError(
            "endpoint recovery and powers must cover the declared minute clock"
        )

    model = fleet.model_copy(update={"resources": resources})
    state = MultiDeviceState(
        p_mw=tuple(opening.p_mw[i] for i in axes),
        q_mvar=tuple(opening.q_mvar[i] for i in axes),
        storage_energy_mwh=opening.storage_energy_mwh,
    )
    held_q = state.q_mvar
    accepted: list[tuple[float, ...]] = []
    correction: tuple[TubeCommand, ...] = ()
    failure: StorageEndpointFailure | None = None
    maximum_error = 0.0
    begin_recovery = len(rows) - recovery_minutes
    for minute, row in enumerate(rows):
        try:
            if minute < begin_recovery:
                targets_mw: list[float] = []
                for resource, p, end in zip(resources, state.p_mw, row, strict=True):
                    control = held_command_for_endpoint(
                        p,
                        end,
                        resource.alpha_p,
                        active_settling_resolution(model, resource),
                    )
                    radius = (
                        (1 - _RAMP_ROUNDOFF_MARGIN)
                        * resource.ramp_p_mw
                        / resource.alpha_p
                    )
                    targets_mw.append(
                        min(
                            resource.p.high,
                            p + radius,
                            max(resource.p.low, p - radius, control),
                        )
                    )
                command = TubeCommand(p_mw=tuple(targets_mw), q_mvar=held_q)
            else:
                if minute == begin_recovery:
                    hold = TubeCommand(p_mw=state.p_mw, q_mvar=held_q)
                    correction = held_energy_return_commands(
                        model,
                        state,
                        (hold,) * recovery_minutes,
                        {
                            key: Interval(low=value, high=value)
                            for key, value in terminal_mwh.items()
                        },
                    )
                command = correction[minute - begin_recovery]
            certify_device_transition(model, point_box(state), command)
        except ValueError as error:
            failure = StorageEndpointFailure(minute + 1, str(error))
            break
        state = propagate_device_command(model, state, command)
        if minute < begin_recovery:
            error_mw = max(abs(a - b) for a, b in zip(state.p_mw, row, strict=True))
            maximum_error = max(maximum_error, error_mw)
            if maximum_error > _ENDPOINT_TOLERANCE_MW:
                failure = StorageEndpointFailure(
                    minute + 1,
                    "planned active endpoint exceeds the actuator's reachable range",
                )
                break
        accepted.append(command.p_mw)
    if failure is None and any(
        not isclose(
            state.storage_energy_mwh[key],
            target,
            abs_tol=_INVENTORY_TOLERANCE_MWH,
            rel_tol=0,
        )
        for key, target in terminal_mwh.items()
    ):
        failure = StorageEndpointFailure(
            len(rows), "storage missed the original terminal energy"
        )
    return StorageEndpointTracking(
        recovery_minutes,
        maximum_error,
        state.storage_energy_mwh,
        dict(zip(keys, zip(*accepted, strict=True), strict=True))
        if failure is None
        else None,
        failure,
    )
