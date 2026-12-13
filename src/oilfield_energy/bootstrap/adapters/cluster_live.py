"""Compose example identity with workflow observations at the web adapter boundary."""
from typing import Literal

from pydantic import RootModel

from oilfield_energy.modules.studies.contracts import (
    ClusterRunInputs,
    ClusterTimeSeriesPoint,
    Patent2Inputs,
)
from oilfield_energy.workflows.cluster_execution.contracts_live import (
    ClusterCycle,
    ClusterInitial,
    ClusterWindow,
    DisplayEvent,
)


class ClusterStudy(DisplayEvent):
    kind: Literal["cluster_study"]
    inputs: Patent2Inputs


class ClusterRunInputEvent(DisplayEvent):
    kind: Literal["cluster_run_inputs"]
    inputs: ClusterRunInputs


class ClusterReference(DisplayEvent):
    kind: Literal["cluster_reference"]
    points: tuple[ClusterTimeSeriesPoint, ...]
    interval_minutes: float


class ClusterLiveEvent(RootModel[
    ClusterStudy | ClusterRunInputEvent | ClusterReference | ClusterInitial | ClusterCycle | ClusterWindow
]):
    pass
