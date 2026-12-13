"""Versioned fixed-state comparisons from explicit gross loads and P/Q injections."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import hypot, isfinite
from typing import ClassVar, Literal, cast

from pydantic import ConfigDict

from ...modules.dispatch.contracts import ResourceType
from ...modules.grid.contracts import NetworkModelV2
from ...modules.power_flow.contracts import NetworkSecurityLimits
from ...modules.resources.contracts import WindReactiveCapability


def require_finite_number(value: object, name: str) -> None:
    if isinstance(value, (bool, str)) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")


def _identity(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty")


@dataclass(frozen=True)
class DeviceState:
    """P/Q positive into the network; storage charging is negative P.

    Optional capability bounds are reported, never used to clip the requested state.
    """

    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    resource_id: str
    bus_id: str
    resource_type: ResourceType
    p_mw: float
    q_mvar: float
    in_service: bool
    p_min_mw: float | None = None
    p_max_mw: float | None = None
    q_min_mvar: float | None = None
    q_max_mvar: float | None = None
    s_max_mva: float | None = None
    # Retain the curve, not a Q bound resolved at a different active power.
    # May include a stricter operating ratio than the equipment's own rating.
    wind_reactive_capability: WindReactiveCapability | None = None

    def __post_init__(self) -> None:
        _identity(self.resource_id, "resource_id")
        _identity(self.bus_id, "bus_id")
        if (
            not isinstance(cast(object, self.resource_type), ResourceType)
            or type(self.in_service) is not bool
        ):
            raise ValueError("resource_type and in_service must be explicit typed values")
        for name in (
            "p_mw",
            "q_mvar",
            "p_min_mw",
            "p_max_mw",
            "q_min_mvar",
            "q_max_mvar",
            "s_max_mva",
        ):
            value = getattr(self, name)
            if value is not None:
                require_finite_number(value, name)
        if cast(object, self.p_mw) is None or cast(object, self.q_mvar) is None:
            raise ValueError("device P/Q cannot be missing")
        require_finite_number(hypot(self.p_mw, self.q_mvar), "device apparent power")
        if not self.in_service and (self.p_mw != 0 or self.q_mvar != 0):
            raise ValueError("out-of-service devices must explicitly have zero P/Q")
        for low, high in ((self.p_min_mw, self.p_max_mw), (self.q_min_mvar, self.q_max_mvar)):
            if low is not None and high is not None and low > high:
                raise ValueError("capability lower bound exceeds upper bound")
        if self.s_max_mva is not None and self.s_max_mva <= 0:
            raise ValueError("s_max_mva must be positive")
        if self.wind_reactive_capability is not None and (
            self.resource_type is not ResourceType.WIND
            # Dataclass construction also has untyped callers; validate the
            # runtime object even though this field has a declared annotation.
            or not isinstance(cast(object, self.wind_reactive_capability), WindReactiveCapability)
        ):
            raise ValueError("wind capability requires a wind device and a typed curve")

    @property
    def capability_complete(self) -> bool:
        """A wind curve with ratio=None explicitly declares converter-only data.

        An absent curve is unknown, not an implicit declaration of that model.
        """
        return all(
            value is not None
            for value in (
                self.p_min_mw,
                self.p_max_mw,
                self.q_min_mvar,
                self.q_max_mvar,
                self.s_max_mva,
            )
        ) and (
            self.resource_type is not ResourceType.WIND or self.wind_reactive_capability is not None
        )


@dataclass(frozen=True)
class BusLoadState:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    bus_id: str
    p_mw: float
    q_mvar: float

    def __post_init__(self) -> None:
        _identity(self.bus_id, "bus_id")
        require_finite_number(self.p_mw, "load P")
        require_finite_number(self.q_mvar, "load Q")
        if self.p_mw < 0:
            raise ValueError("gross load P must be nonnegative; model generation as a device")


@dataclass(frozen=True)
class FixedStateSnapshot:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    snapshot_id: str
    at: datetime
    source: str
    load_basis: Literal["gross_bus_load"]
    slack_voltage_pu: float
    quality_valid: bool
    coherent: bool
    loads: tuple[BusLoadState, ...]
    devices: tuple[DeviceState, ...]

    def __post_init__(self) -> None:
        _identity(self.snapshot_id, "snapshot_id")
        _identity(self.source, "source")
        if not isinstance(cast(object, self.at), datetime) or self.at.utcoffset() is None:
            raise ValueError("snapshot timestamp must include a timezone")
        if self.load_basis != "gross_bus_load":
            raise ValueError("only explicitly identified gross bus loads are supported")
        require_finite_number(self.slack_voltage_pu, "slack_voltage_pu")
        if self.slack_voltage_pu <= 0:
            raise ValueError("slack_voltage_pu must be positive")
        if type(self.quality_valid) is not bool or type(self.coherent) is not bool:
            raise ValueError("quality and coherence must be explicit booleans")
        object.__setattr__(self, "loads", tuple(self.loads))
        object.__setattr__(self, "devices", tuple(self.devices))
        if len({x.bus_id for x in self.loads}) != len(self.loads):
            raise ValueError("each gross bus load must appear exactly once")
        if len({x.resource_id for x in self.devices}) != len(self.devices):
            raise ValueError("device IDs must be unique, even on the same bus")


@dataclass(frozen=True)
class DevicePerturbation:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    resource_id: str
    quantity: Literal["p_mw", "q_mvar"]
    delta: float

    def __post_init__(self) -> None:
        _identity(self.resource_id, "resource_id")
        if self.quantity not in ("p_mw", "q_mvar"):
            raise ValueError("quantity must be p_mw or q_mvar; the other quantity stays fixed")
        require_finite_number(self.delta, "delta")


@dataclass(frozen=True)
class ComparisonRequest:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    schema_version: Literal["fixed-device-comparison-v1", "fixed-device-comparison-v2"]
    network: NetworkModelV2
    operating_mode_id: str
    snapshot: FixedStateSnapshot
    perturbation: DevicePerturbation
    limits: NetworkSecurityLimits
    require_field_approval: bool = False

    def __post_init__(self) -> None:
        if self.schema_version not in ("fixed-device-comparison-v1", "fixed-device-comparison-v2"):
            raise ValueError("unsupported comparison schema version")
        if self.schema_version == "fixed-device-comparison-v1" and any(
            d.wind_reactive_capability is not None for d in self.snapshot.devices
        ):
            raise ValueError("wind capability curves require fixed-device-comparison-v2")
        _identity(self.operating_mode_id, "operating_mode_id")
        if type(self.require_field_approval) is not bool:
            raise ValueError("require_field_approval must be boolean")
