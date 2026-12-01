"""Regional projections of an offline P/Q schedule under one commit authority."""

from collections.abc import Sequence

from oilfield_energy.modules.control.api import approach_device_command
from oilfield_energy.modules.resources.contracts import DeviceState, TubeCommand
from oilfield_energy.modules.studies.api import command_candidates, command_receipts
from oilfield_energy.modules.studies.contracts import (
    DeviceCommandEvent,
    DeviceCommandReceipt,
)

from .contracts_safety import ClusterSafetyDomain, ClusterSafetyStep
from .safety_network import model_at


def cluster_command_candidates(
    domain: ClusterSafetyDomain,
    states: tuple[DeviceState, ...],
    base: tuple[TubeCommand, ...],
    events: Sequence[DeviceCommandEvent],
    minute: int,
) -> tuple[tuple[TubeCommand, ...], ...]:
    names = {region.region for region in domain.regions}
    if any(event.target not in names for event in events):
        raise ValueError("设备指令的目标区域不在当前集群")
    by_member = tuple(
        command_candidates(
            model_at(region, minute),
            state,
            command,
            tuple(event for event in events if event.target == region.region),
            model_at(region, minute + 1),
            rated_model=region.devices,
            project=approach_device_command,
        )
        for region, state, command in zip(domain.regions, states, base, strict=True)
    )
    direct = tuple(choices[0] for choices in by_member)
    projected = tuple(choices[-1] for choices in by_member)
    return (direct,) if projected == direct else (direct, projected)


def cluster_command_receipts(
    domain: ClusterSafetyDomain,
    step: ClusterSafetyStep,
    events: Sequence[DeviceCommandEvent],
    *,
    adopted: bool,
    reason: str,
) -> tuple[DeviceCommandReceipt, ...]:
    failure = step.external_failure or next(
        (trace.failure for trace in step.simulation if trace.failure), None
    )
    return tuple(
        receipt
        for region, command, state in zip(
            domain.regions, step.commands, step.after, strict=True
        )
        for receipt in command_receipts(
            region.devices,
            tuple(event for event in events if event.target == region.region),
            step.minute,
            adopted=adopted,
            command=command,
            after=state,
            reason=failure if adopted and failure else reason,
            confirmed=not failure,
        )
    )
