"""Deterministic command selection and reporting, without execution authority."""

from collections.abc import Sequence
from typing import Protocol

from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import validate_resource_box
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    DeviceState,
    MultiDeviceBox,
    TubeCommand,
)

from .contracts_device_commands import DeviceCommandEvent, DeviceCommandReceipt


class CommandProjection(Protocol):
    def __call__(
        self,
        model: DeviceModel,
        state: DeviceState,
        target: TubeCommand,
        /,
        *,
        next_model: DeviceModel,
    ) -> TubeCommand: ...


def active_device_commands(
    events: Sequence[DeviceCommandEvent],
    minute: int,
) -> tuple[DeviceCommandEvent, ...]:
    return tuple(
        event for event in events if event.start_minute <= minute < event.end_minute
    )


def command_candidates(
    model: DeviceModel,
    state: DeviceState,
    base: TubeCommand,
    events: Sequence[DeviceCommandEvent],
    next_model: DeviceModel,
    *,
    rated_model: DeviceModel,
    project: CommandProjection,
) -> tuple[TubeCommand, ...]:
    """Overlay requested devices and preserve all other commands."""
    if not events:
        return (base,)
    indices = {r.resource_id: i for i, r in enumerate(model.resources)}
    p, q = list(base.p_mw), list(base.q_mvar)
    requested: set[int] = set()
    for event in events:
        i = indices.get(event.device_id)
        if i is None:
            raise ValueError(f"设备 {event.device_id} 在当前运行中未启用")
        if i in requested:
            raise ValueError(f"设备 {event.device_id} 同时收到多条编排指令")
        requested.add(i)
        resource = rated_model.resources[i]
        validate_resource_box(
            resource,
            PowerInterval(low=event.p_mw, high=event.p_mw),
            PowerInterval(low=event.q_mvar, high=event.q_mvar),
        )
        p[i], q[i] = event.p_mw, event.q_mvar
    direct = TubeCommand(p_mw=tuple(p), q_mvar=tuple(q))
    try:
        local = project(model, state, direct, next_model=next_model)
    except ValueError:
        return (direct,)
    adapted = TubeCommand(
        p_mw=tuple(local.p_mw[i] if i in requested else p[i] for i in range(len(p))),
        q_mvar=tuple(
            local.q_mvar[i] if i in requested else q[i] for i in range(len(q))
        ),
    )
    return (direct,) if adapted == direct else (direct, adapted)


def check_command_energy(
    box: DeviceBox, bounds: dict[str, tuple[float, float]]
) -> None:
    if not bounds:
        return
    if not isinstance(box, MultiDeviceBox):
        raise ValueError("设备指令无法核对逐台储能的到期电量")
    for key, (low, high) in bounds.items():
        energy = box.storage_energy_mwh.get(key)
        if energy is None or energy.low < low or energy.high > high:
            raise ValueError(f"设备指令未满足 {key} 的到期电量约束")


def command_receipts(
    model: DeviceModel,
    events: Sequence[DeviceCommandEvent],
    minute: int,
    *,
    adopted: bool,
    command: TubeCommand,
    after: DeviceState,
    reason: str,
    confirmed: bool = True,
    released_early: bool = False,
) -> tuple[DeviceCommandReceipt, ...]:
    indices = {row.resource_id: i for i, row in enumerate(model.resources)}
    receipts: list[DeviceCommandReceipt] = []
    for event in events:
        i = indices.get(event.device_id)
        actual_p = after.p_mw[i] if i is not None else None
        actual_q = after.q_mvar[i] if i is not None else None
        if not adopted:
            status = "rejected"
        elif not confirmed or actual_p is None or actual_q is None:
            status = "unconfirmed"
        elif released_early and minute + 1 < event.end_minute:
            status = "released_early"
        elif (
            abs(actual_p - event.p_mw) <= 1e-6 and abs(actual_q - event.q_mvar) <= 1e-6
        ):
            status = "reached"
        elif minute + 1 >= event.end_minute:
            status = "expired"
        else:
            status = "executing"
        receipts.append(
            DeviceCommandReceipt(
                request=event,
                accepted=adopted,
                status=status,
                reason=reason,
                applied_p_mw=command.p_mw[i] if i is not None else None,
                applied_q_mvar=command.q_mvar[i] if i is not None else None,
                actual_p_mw=actual_p,
                actual_q_mvar=actual_q,
            )
        )
    return tuple(receipts)
