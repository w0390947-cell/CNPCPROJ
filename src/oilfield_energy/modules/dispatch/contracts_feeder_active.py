"""Inputs and results for approximate radial-feeder active-power planning."""

from dataclasses import dataclass, field
from typing import Literal

from oilfield_energy.modules.resources.contracts import DeviceModel, MultiDeviceModel

from .contracts_renewable import RenewablePlanningTopology

FeederClippingMode = Literal[
    "hold_within_availability",
    "relaxed_switch_clip",
    "exact_switch_clip",
    "fixed_switch_clip",
]


@dataclass(frozen=True)
class FeederActiveSettings:
    sample_seconds: int
    storage_margin_mwh: float
    receiving_margin_mw: float
    solver_seconds: float
    clipping: FeederClippingMode = "hold_within_availability"
    objective: Literal["purchased_energy", "bill"] = "purchased_energy"
    held_switch_period_minutes: int | None = None
    aggregate_renewable_ramp: bool = False


@dataclass(frozen=True)
class FeederActiveLoad:
    bus: str
    lower_mw: float
    upper_mw: float


@dataclass(frozen=True)
class FeederActiveHorizon:
    topology: RenewablePlanningTopology
    devices: MultiDeviceModel
    minute_models: tuple[DeviceModel, ...]
    loads: tuple[tuple[FeederActiveLoad, ...], ...]
    prices_cny_per_mwh: tuple[float, ...]
    storage_throughput_cny_per_mwh: float | None


@dataclass(frozen=True)
class SlotStorageSchedule:
    charge_mw: tuple[float, ...]
    discharge_mw: tuple[float, ...]
    end_energy_mwh: tuple[float, ...]


@dataclass(frozen=True)
class FeederActivePlan:
    purchase_mwh: tuple[float, ...]
    renewable_mw: dict[str, tuple[float, ...]]
    renewable_closing_mw: dict[str, tuple[float, ...]]
    storage: dict[str, SlotStorageSchedule]
    storage_endpoint_mw: dict[str, tuple[float, ...]]
    simultaneous_storage_minutes: int
    maximum_capability_relaxation_mw: float
    clipping_binary_count: int


@dataclass(frozen=True)
class ObservedActiveInputs:
    """Recorded bounds for offline comparisons on the same minute grid."""

    availability_mw: tuple[tuple[float, ...], ...]
    load_mw: dict[int, tuple[tuple[float, float], ...]]
    renewable_left_limits: tuple[tuple[tuple[tuple[int, float], ...], ...], ...] = ()
    feeder_left_limits: dict[int, tuple[tuple[tuple[int, float], ...], ...]] = field(
        default_factory=dict[int, tuple[tuple[tuple[int, float], ...], ...]],
    )
    closing_load_mw: dict[int, tuple[float, ...]] = field(
        default_factory=dict[int, tuple[float, ...]],
    )
