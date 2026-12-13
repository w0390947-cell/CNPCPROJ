"""Typed, versioned recipe for the synthetic Shancheng study."""

from dataclasses import dataclass
from enum import Enum
from math import isfinite
from typing import Annotated, Literal, get_args

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from oilfield_energy.modules.resources.contracts import WindReactivePolicy

from .contracts_cluster_inputs import ClusterInputBranch as ClusterInputBranch
from .contracts_cluster_inputs import ClusterInputRegion as ClusterInputRegion
from .contracts_cluster_inputs import ClusterRunInputs as ClusterRunInputs
from .contracts_cluster_inputs import ClusterTimeSeriesPoint as ClusterTimeSeriesPoint
from .contracts_communication import CommunicationConfig as CommunicationConfig
from .contracts_communication import CommunicationMetrics as CommunicationMetrics
from .contracts_device_commands import DeviceCommandEvent as DeviceCommandEvent
from .contracts_device_commands import DeviceCommandReceipt as DeviceCommandReceipt
from .contracts_external import DisturbanceSettings as DisturbanceSettings
from .contracts_external import ExecutionEvent as ExecutionEvent
from .contracts_external import ExternalCycle as ExternalCycle
from .contracts_external import ExternalLoad as ExternalLoad
from .contracts_external import ExternalSample as ExternalSample
from .contracts_external import RandomExecutionEvent as RandomExecutionEvent
from .contracts_external import RenewableExecutionEvent as RenewableExecutionEvent
from .contracts_external import SamplingStepSeconds as SamplingStepSeconds
from .contracts_external import SecondInputPolicy as SecondInputPolicy
from .contracts_patent2 import Patent2Branch as Patent2Branch
from .contracts_patent2 import Patent2Evidence as Patent2Evidence
from .contracts_patent2 import Patent2Inputs as Patent2Inputs
from .contracts_patent2 import Patent2Region as Patent2Region
from .contracts_patent2 import Patent2RunRequest as Patent2RunRequest
from .contracts_patent2 import Patent2Scenario as Patent2Scenario
from .contracts_sampling import ExecutionTrace as ExecutionTrace
from .contracts_sampling import RenewableHeldNetworkEvidence as RenewableHeldNetworkEvidence
from .contracts_sampling import SampledNetworkMetrics as SampledNetworkMetrics

PackagedRegion = Literal["SC", "YA_B", "YA_C"]
PACKAGED_REGIONS = get_args(PackagedRegion)
RegionId = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,31}$")]


class StrictModel(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class NetworkScenarioSummaryMetadata(StrictModel, frozen=True):
    """Versioned archive metadata, separate from legacy calculation objects."""

    schema_version: Literal["network-scenarios-v2"]
    scope: Literal["fixed_injection_balanced_radial_static_screening"]
    inputs_valid: bool | None
    all_final_states_secure: bool
    all_immediate_states_secure: bool
    n_minus_one_coverage_complete: bool
    field_acceptance_certified: Literal[False]


class ResourceSpec(StrictModel, frozen=True):
    resource_id: str
    bus_id: str
    kind: Literal["wind", "pv", "storage", "svg"]
    p_max_mw: float = Field(ge=0)
    s_max_mva: float = Field(gt=0)
    q_max_mvar: float = Field(ge=0)
    capacity_provenance: str | None = Field(default=None, min_length=1)


class LoadSpec(StrictModel, frozen=True):
    bus_id: str
    peak_mw: float = Field(gt=0)
    power_factor: float = Field(gt=0, le=1)


class StorageSpec(StrictModel, frozen=True):
    energy_mwh: float = Field(gt=0)
    minimum_mwh: float = Field(ge=0)
    initial_mwh: float = Field(gt=0)
    eta_charge: float = Field(gt=0, le=1)
    eta_discharge: float = Field(gt=0, le=1)


class RegionalStudySpec(StrictModel, frozen=True):
    """Shared electrical and time-grid constraints of a single regional study."""

    schema_version: str
    wind_reactive_policy: WindReactivePolicy | None = None
    region_id: RegionId
    dataset_id: str
    revision: str
    synthetic: Literal[True]
    seed: int = Field(ge=0)
    start: AwareDatetime
    intervals: int = Field(ge=4, le=96)
    interval_minutes: Literal[15]
    network: dict[str, JsonValue]
    resources: tuple[ResourceSpec, ...]
    loads: tuple[LoadSpec, ...]
    storage: StorageSpec
    pcc_min_mw: float = Field(gt=0)
    pcc_max_mw: float = Field(gt=0)
    pf_min: float = Field(gt=0, le=1)
    voltage_min_pu: float = Field(gt=0)
    voltage_max_pu: float = Field(gt=0)
    solver_seconds: float = Field(gt=0)
    rolling_horizon_intervals: int = Field(ge=1, le=16)

    @model_validator(mode="after")
    def validate_recipe(self) -> "RegionalStudySpec":
        if self.schema_version.endswith("-v2"):
            if self.wind_reactive_policy is None:
                raise ValueError("v2 study requires an explicit wind reactive policy")
            if any(r.kind == "wind" and not r.capacity_provenance for r in self.resources):
                raise ValueError("v2 wind ratings require capacity provenance")
        elif self.wind_reactive_policy is not None:
            raise ValueError("explicit wind policies require a v2 study")
        known = set(self.bus_ids)
        if self.network.get("pcc_bus_id") not in known:
            raise ValueError(f"{self.region_id} 的 PCC 母线 {self.network.get('pcc_bus_id')} 不存在")
        for device in self.resources:
            if device.bus_id not in known:
                raise ValueError(f"设备 {device.resource_id} 引用的母线 {device.bus_id} 不存在")
        for load in self.loads:
            if load.bus_id not in known:
                raise ValueError(f"负荷引用的母线 {load.bus_id} 不存在")
        if self.pcc_min_mw >= self.pcc_max_mw or self.voltage_min_pu >= self.voltage_max_pu:
            raise ValueError("invalid study limits")
        if not self.storage.minimum_mwh < self.storage.initial_mwh <= self.storage.energy_mwh:
            raise ValueError("invalid storage initial state")
        if len({r.resource_id for r in self.resources}) != len(self.resources):
            raise ValueError("duplicate resource ID")
        kinds = [r.kind for r in self.resources]
        missing = [
            message for ok, message in (
                (kinds.count("storage") == 1, "恰好一台储能 PCS"),
                (kinds.count("svg") == 1, "恰好一台 SVG"),
                ("wind" in kinds, "至少一台风机"),
                ("pv" in kinds, "至少一台光伏"),
            ) if not ok
        ]
        if missing:
            if not self.loads:
                missing.append("至少一项负荷")
            raise ValueError(f"{self.region_id} 需要" + "、".join(missing))
        renewable_buses: set[str] = set()
        for device in self.resources:
            if device.kind in ("wind", "pv"):
                if device.bus_id in renewable_buses:
                    raise ValueError(f"母线 {device.bus_id} 重复接入风光设备，请为 {device.resource_id} 选择独立母线")
                renewable_buses.add(device.bus_id)
        if len({load.bus_id for load in self.loads}) != len(self.loads):
            raise ValueError("duplicate load bus")
        return self

    @property
    def bus_ids(self) -> tuple[str, ...]:
        buses = self.network.get("buses")
        if not isinstance(buses, list):
            raise ValueError("network buses required")
        result: list[str] = []
        for bus in buses:
            if not isinstance(bus, dict) or not isinstance(bus.get("bus_id"), str):
                raise ValueError("invalid network bus")
            result.append(str(bus["bus_id"]))
        if not result or len(set(result)) != len(result):
            raise ValueError("empty or duplicate network buses")
        return tuple(result)


class StudySpec(RegionalStudySpec, frozen=True):
    schema_version: Literal["shancheng-simulation-v1", "shancheng-simulation-v2", "SC-simulation-v1", "SC-simulation-v2"]
    region_id: PackagedRegion = "SC"


class UnifiedDataset(StrictModel, frozen=True):
    """One version owns all regional recipes; variants retain their lineage."""

    schema_version: Literal["oilfield-unified-dataset-v1", "oilfield-unified-dataset-v2"]
    dataset_id: str
    revision: str
    synthetic: Literal[True]
    cluster_import_limit_mw: float = Field(gt=0)
    regions: tuple[StudySpec, ...]

    @model_validator(mode="after")
    def validate_identity(self) -> "UnifiedDataset":
        if len(self.regions) != 3 or {r.region_id for r in self.regions} != {"SC", "YA_B", "YA_C"}:
            raise ValueError("unified dataset requires SC, YA_B and YA_C")
        first = self.regions[0]
        for region in self.regions:
            if region.schema_version.rsplit("-", 1)[-1] != self.schema_version.rsplit("-", 1)[-1]:
                raise ValueError("dataset and regional schema versions differ")
            if (region.dataset_id, region.revision) != (self.dataset_id, self.revision):
                raise ValueError("regional dataset identity mismatch")
            if (region.start, region.intervals, region.interval_minutes, region.pf_min) != (
                first.start,
                first.intervals,
                first.interval_minutes,
                first.pf_min,
            ):
                raise ValueError("regional time axis or common security limits differ")
        ids = [r.resource_id for region in self.regions for r in region.resources]
        if len(ids) != len(set(ids)):
            raise ValueError("resource IDs must be globally unique")
        return self


class EventType(str, Enum):
    LOAD_DROP = "load_drop"
    LOAD_SURGE = "load_surge"
    COMMUNICATION_PACKET_LOSS = "communication_packet_loss"
    COMMUNICATION_OUTAGE = "communication_outage"


class EventTimeAxis(str, Enum):
    CLOCK_MINUTE = "clock_minute"
    COORDINATION_ITERATION = "coordination_iteration"


class ScenarioEventRecord(BaseModel, frozen=True):
    """Stored event description; reading evidence does not authorize execution."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    event_id: str = Field(min_length=1, max_length=48)
    event_type: EventType | Literal["pv_surge", "wind_surge"]
    target: RegionId
    time_axis: EventTimeAxis
    start: float = Field(ge=0.0)
    end: float = Field(gt=0.0)
    magnitude: float = Field(default=1.0, gt=0.0, le=5.0)
    label: str = Field(default="场景事件", min_length=1, max_length=80)

    @model_validator(mode="after")
    def validate_interval_and_axis(self) -> "ScenarioEventRecord":
        if self.end <= self.start:
            raise ValueError("event end must be greater than start")
        if self.time_axis is EventTimeAxis.CLOCK_MINUTE and (
            self.end > 2880 or self.end - self.start > 1440
        ):
            raise ValueError("clock-minute events may extend into the next day for up to 24 hours")
        physical = {
            "pv_surge",
            "wind_surge",
            EventType.LOAD_DROP,
            EventType.LOAD_SURGE,
        }
        if self.event_type in physical and self.time_axis is not EventTimeAxis.CLOCK_MINUTE:
            raise ValueError("physical events require clock_minute time axis")
        if (
            self.event_type
            in {
                EventType.COMMUNICATION_PACKET_LOSS,
                EventType.COMMUNICATION_OUTAGE,
            }
            and self.time_axis is not EventTimeAxis.COORDINATION_ITERATION
        ):
            raise ValueError("communication events require coordination_iteration time axis")
        if self.event_type is EventType.COMMUNICATION_PACKET_LOSS and self.magnitude > 1.0:
            raise ValueError("packet-loss magnitude is a probability and must not exceed 1")
        if (
            self.event_type in {"pv_surge", "wind_surge", EventType.LOAD_SURGE}
            and self.magnitude < 1.0
        ):
            raise ValueError("surge event magnitude must be at least 1")
        if self.event_type is EventType.LOAD_DROP and self.magnitude > 1.0:
            raise ValueError("load-drop magnitude must not exceed 1")
        return self


class ScenarioEvent(ScenarioEventRecord, frozen=True):
    """Executable load event on the study clock."""

    event_type: Literal[EventType.LOAD_SURGE, EventType.LOAD_DROP]
    time_axis: Literal[EventTimeAxis.CLOCK_MINUTE]

    def clock_window(self, first_minute: float) -> tuple[float, float]:
        """Locate a local clock interval on the study's continuous minute axis."""
        day = first_minute // 1440 * 1440
        if self.end <= 1440 and day + self.end <= first_minute:
            day += 1440
        return day + self.start, day + self.end


@dataclass(frozen=True)
class CommunicationFaultWindow:
    """Inclusive iteration window; packet loss retains explicit global semantics."""

    event_id: str
    kind: Literal["outage", "packet_loss"]
    scope: Literal["region", "global"]
    target: str | None
    start: int
    end: int
    probability: float

    def __post_init__(self) -> None:
        if not self.event_id or any(
            type(tick) is not int or tick < 1 for tick in (self.start, self.end)
        ):
            raise ValueError("event ID and positive integer ticks required")
        if not isfinite(self.probability) or not 0 <= self.probability <= 1:
            raise ValueError("event probability must be finite and in [0, 1]")
        if self.end < self.start:
            raise ValueError("fault window end must not precede start")
        if self.kind not in ("outage", "packet_loss"):
            raise ValueError("unsupported communication fault kind")
        if self.kind == "outage":
            if self.scope != "region" or not self.target or self.probability != 1:
                raise ValueError("outage requires a region and probability one")
        elif self.scope != "global" or self.target is not None:
            raise ValueError("packet loss is global; target must be null")


@dataclass(frozen=True)
class CommunicationEventExecution:
    """Observed coverage, not a claim that one event alone caused each drop."""

    window: CommunicationFaultWindow
    status: Literal["executed", "partially_executed", "not_reached"]
    observed_ticks: tuple[int, ...]
    matched_messages: int
    dropped_while_active: int
