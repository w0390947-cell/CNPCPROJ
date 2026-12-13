"""File contract for inspecting sourced networks independently of solver eligibility."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.modules.studies.contracts import (
    DeviceCommandEvent,
    EventTimeAxis,
    EventType,
    ExecutionEvent,
    RandomExecutionEvent,
    ScenarioEvent,
)

from .contracts_energy_events import StorageEnergyEvent
from .contracts_fleet import FleetClusterLimits, SingleFleetProfile

Label = Annotated[str, Field(min_length=1, max_length=240)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.:\-]{0,95}$")]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]


def execution_region_id(region: str) -> str:
    return region.replace("-", "_").replace(".", "_").replace(":", "_").upper()[:32]


class InventoryRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InventoryNode(InventoryRecord):
    id: Identifier
    station: Label
    name: Label
    voltage_kv: Positive | None
    external: bool = False


class InventoryBranch(InventoryRecord):
    name: Label
    start: Identifier
    end: Identifier
    source: Label
    rating_mva: Positive | None


class InstalledResource(InventoryRecord):
    id: Identifier
    name: Label
    node: Identifier
    kind: Literal["wind", "pv", "storage", "svg"]
    capacity: Positive
    energy_mwh: Positive | None
    source: Label

    @model_validator(mode="after")
    def storage_energy(self) -> Self:
        if (self.kind == "storage") != (self.energy_mwh is not None):
            raise ValueError("Only storage records require energy_mwh")
        return self


class BusImpedance(InventoryRecord):
    node: Identifier
    large_mode_ohm: Positive
    small_mode_ohm: Positive
    source: Label


class InventoryRegion(InventoryRecord):
    id: Identifier
    title: Label
    boundary: Label
    notes: list[Label] = Field(max_length=64)
    nodes: list[InventoryNode] = Field(min_length=1, max_length=500)
    branches: list[InventoryBranch] = Field(max_length=1000)
    resources: list[InstalledResource] = Field(max_length=1000)
    impedances: list[BusImpedance] = Field(max_length=500)
    meters: list[Label] = Field(max_length=500)
    diagram_caption: Label
    diagram_width: int = Field(gt=0, le=8192)
    diagram_height: int = Field(gt=0, le=8192)
    diagram_png: Annotated[str, Field(max_length=1500000, pattern=r"^iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$")] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def references(self) -> Self:
        nodes = {n.id for n in self.nodes}
        if len(nodes) != len(self.nodes) or len({r.id for r in self.resources}) != len(
            self.resources
        ):
            raise ValueError("Duplicate node or resource ID")
        if any(
            b.start not in nodes or b.end not in nodes or b.start == b.end
            for b in self.branches
        ):
            raise ValueError("Invalid branch endpoints")
        if any(r.node not in nodes for r in [*self.resources, *self.impedances]):
            raise ValueError("Unknown resource or impedance node")
        return self


class InventorySource(InventoryRecord):
    filename: Label
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class InventoryTie(InventoryRecord):
    name: Label
    first_region: Identifier
    first_node: Identifier
    second_region: Identifier
    second_node: Identifier
    source: Label


class NetworkInventory(InventoryRecord):
    """Installed MW (wind/PCS), kWp (PV), Mvar (SVG), and MWh (storage)."""

    version: Literal["network-inventory-v1"]
    title: Label
    members: list[Identifier] = Field(min_length=1, max_length=32)
    regions: list[InventoryRegion] = Field(min_length=1, max_length=32)
    sources: list[InventorySource] = Field(max_length=50)
    ties: list[InventoryTie] = Field(max_length=500)

    @model_validator(mode="after")
    def member_identity(self) -> Self:
        if self.members != [r.id for r in self.regions] or len(
            set(self.members)
        ) != len(self.members):
            raise ValueError(
                "Cluster members must reference each single case exactly once in order"
            )
        endpoints = {(r.id, n.id) for r in self.regions for n in r.nodes}
        for tie in self.ties:
            if tie.first_region == tie.second_region or (
                (tie.first_region, tie.first_node) not in endpoints
                or (tie.second_region, tie.second_node) not in endpoints
            ):
                raise ValueError("Invalid inter-region tie")
        return self


class SavedNetworkMember(InventoryRecord):
    case_id: str = Field(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")
    input_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class EmbeddedMemberSource(InventoryRecord):
    region: Identifier
    case_id: str = Field(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")
    input_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    title: Label


class CaseLoadEvent(ScenarioEvent, frozen=True):
    """A load event addressed to a member of the stored network."""

    event_type: Literal[EventType.LOAD_SURGE, EventType.LOAD_DROP]
    target: Identifier  # The saved network member ID, before runtime region normalization.
    time_axis: Literal[EventTimeAxis.CLOCK_MINUTE]


class NetworkResearchCase(InventoryRecord):
    version: Literal["research-network-v1"]
    title: str = Field(min_length=1, max_length=100)
    network: NetworkInventory
    member_cases: list[SavedNetworkMember] = Field(max_length=32)
    fleet_profile: SingleFleetProfile | None = Field(default=None, exclude_if=lambda value: value is None)
    cluster_limits: FleetClusterLimits | None = Field(default=None, exclude_if=lambda value: value is None)
    region_profiles: dict[str, SingleFleetProfile] = Field(default_factory=dict, exclude_if=lambda value: not value)
    portable: bool = Field(default=False, exclude_if=lambda value: not value)
    source_recipe_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$", exclude_if=lambda value: value is None)
    member_sources: tuple[EmbeddedMemberSource, ...] = Field(default=(), exclude_if=lambda value: not value)
    # Composition retains all member events in the draft. Saving checks the run limit.
    events: tuple[CaseLoadEvent, ...] | None = Field(
        default=None,
        max_length=640,
        exclude_if=lambda value: value is None,
    )
    execution_events: tuple[ExecutionEvent, ...] = Field(
        default=(), max_length=640, exclude_if=lambda value: not value,
    )
    storage_energy_events: tuple[StorageEnergyEvent, ...] | None = Field(
        default=None, max_length=640, exclude_if=lambda value: value is None,
    )
    device_command_events: tuple[DeviceCommandEvent, ...] = Field(
        default=(), max_length=640, exclude_if=lambda value: not value,
    )

    def require_simulation_input(self) -> None:
        """Require an executable case at write boundaries while accepting historical records on read."""
        if self.fleet_profile is None and self.cluster_limits is None:
            raise ValueError("研发算例须包含可运行的仿真输入")
        if len({execution_region_id(region) for region in self.network.members}) != len(self.network.members):
            raise ValueError("集群成员在运行编号转换后重名，请调整成员编号")

    @model_validator(mode="after")
    def member_count(self) -> Self:
        count = len(self.network.regions)
        if self.fleet_profile is not None and count != 1:
            raise ValueError("an executable single profile needs exactly one network member")
        if self.cluster_limits is not None and count < 2:
            raise ValueError("cluster PCC limits require at least two members")
        if self.region_profiles and (
            self.cluster_limits is None or self.member_cases or set(self.region_profiles) != set(self.network.members)
        ):
            raise ValueError("embedded cluster profiles must cover the declared regions")
        if self.member_sources and (not self.region_profiles or [m.region for m in self.member_sources] != self.network.members):
            raise ValueError("embedded member sources must follow the cluster region order")
        if len(self.member_cases) != (count if count > 1 and not self.region_profiles else 0):
            raise ValueError("集群中的每个区域须对应一个已保存的单微网版本")
        events = (
            *(self.events or ()), *self.execution_events,
            *(self.storage_energy_events or ()), *self.device_command_events,
        )
        if len({event.event_id for event in events}) != len(events):
            raise ValueError("算例事件编号须唯一")
        profiles = self.region_profiles.values() if self.fleet_profile is None else (self.fleet_profile,)
        if self.device_command_events and any(p.local_rules for p in profiles):
            raise ValueError("现行运行按站内规则执行，设备 P/Q 候选指令仅适用于优化任务")
        if any(event.target not in self.network.members for event in events):
            raise ValueError("事件目标区域须属于当前算例")
        checkpoints = {(e.target, e.device_id, e.deadline_minute) for e in self.storage_energy_events or ()}
        if len(checkpoints) != len(self.storage_energy_events or ()):
            raise ValueError("同一台储能在同一分钟只能有一个电量目标")
        command_windows: dict[tuple[str, str], list[DeviceCommandEvent]] = {}
        for command in self.device_command_events:
            command_windows.setdefault((command.target, command.device_id), []).append(command)
        for commands in command_windows.values():
            ordered = sorted(commands, key=lambda command: command.start_minute)
            if any(b.start_minute < a.end_minute for a, b in zip(ordered, ordered[1:])):
                raise ValueError("同一台设备的 P/Q 指令有效期不能重叠")
        random_windows: dict[tuple[str, str], list[RandomExecutionEvent]] = {}
        for event in self.execution_events:
            if isinstance(event, RandomExecutionEvent):
                for channel in event.amplitudes():
                    random_windows.setdefault((event.target, channel), []).append(event)
        for windows in random_windows.values():
            windows.sort(key=lambda event: event.start_second)
            if any(next_event.start_second < prior.end_second for prior, next_event in zip(windows, windows[1:])):
                raise ValueError("同一区域同一通道的随机扰动时段不能重叠")
        return self


class NetworkCaseEntry(SavedNetworkMember):
    title: Label
    regions: list[Identifier]


class OpenedResearchCase(InventoryRecord):
    input_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    case: NetworkResearchCase
