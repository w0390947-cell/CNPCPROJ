"""Physical input scope of the single-storage offline study contracts."""

from typing import cast

from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    TubeBox,
    TubeDeviceModel,
    TubeState,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyDomain


def single_storage_model(model: DeviceModel) -> TubeDeviceModel:
    if not isinstance(model, TubeDeviceModel):
        raise ValueError("this offline study requires one storage device per region")
    return model


def single_storage_states(domain: ClusterSafetyDomain) -> tuple[TubeState, ...]:
    states: list[TubeState] = []
    for region in domain.regions:
        if not isinstance(region.initial, TubeState):
            raise ValueError("this offline study requires a single storage state per region")
        states.append(region.initial)
    return tuple(states)


def single_storage_boxes(boxes: tuple[DeviceBox, ...]) -> tuple[TubeBox, ...]:
    if not all(isinstance(box, TubeBox) for box in boxes):
        raise ValueError("this offline study requires single storage enclosures")
    return cast(tuple[TubeBox, ...], boxes)
