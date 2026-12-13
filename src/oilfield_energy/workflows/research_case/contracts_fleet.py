"""An executable single-grid profile attached to a saved network case."""

from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    JsonValue,
    model_validator,
)

from oilfield_energy.modules.power_flow.api import DailyPowerFactorLine

from .contracts_local_pv import LocalOperatingRules

Nonnegative = Annotated[FiniteFloat, Field(ge=0)]
Positive = Annotated[FiniteFloat, Field(gt=0)]
Efficiency = Annotated[Positive, Field(le=1)]


class ProfileValue(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid")


class FleetNetworkObjective(ProfileValue, frozen=True):
    """Frozen compromise policy for the joint interval solver."""

    method: Literal["loss_with_voltage_budget_v1", "economic_reference_v1"] = (
        "loss_with_voltage_budget_v1"
    )
    voltage_budget_pu2: Positive | None = None
    rolling_horizon_intervals: int = Field(default=1, ge=1, le=96)
    coordination: Literal["joint", "regional_offers"] = Field(
        default="joint", exclude_if=lambda value: value == "joint",
    )
    loss_recovery_minutes: int | None = Field(default=None, ge=1, le=10, exclude_if=lambda value: value is None)
    source: str = Field(min_length=1)

    @model_validator(mode="after")
    def budget_for_selected_method(self) -> "FleetNetworkObjective":
        if (self.method == "loss_with_voltage_budget_v1") != (self.voltage_budget_pu2 is not None):
            raise ValueError("only loss_with_voltage_budget_v1 requires a positive voltage budget")
        if self.loss_recovery_minutes is not None and self.method != "loss_with_voltage_budget_v1":
            raise ValueError("a loss recovery horizon requires loss_with_voltage_budget_v1")
        return self


class FleetClusterLimits(ProfileValue, frozen=True):
    import_limit_mw: Positive
    min_power_factor: Efficiency
    source: str = Field(min_length=1)
    startup_generation_fraction: Annotated[Nonnegative, Field(le=1)] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    backup_mode: Literal["invariant", "finite_study"] = Field(
        default="invariant",
        exclude_if=lambda value: value == "invariant",
    )
    network_objective: FleetNetworkObjective | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def recovery_horizon_requires_finite_backup(self) -> "FleetClusterLimits":
        if (
            self.backup_mode != "finite_study"
            and self.network_objective is not None
            and self.network_objective.loss_recovery_minutes is not None
        ):
            raise ValueError("a loss recovery horizon requires a finite study backup")
        return self


class InitialReading(ProfileValue, frozen=True):
    value: FiniteFloat
    source: Literal["measured", "specified"]


class ProfileDevice(ProfileValue, frozen=True):
    initial_p: InitialReading | None = Field(default=None, exclude_if=lambda value: value is None)
    initial_q: InitialReading | None = Field(default=None, exclude_if=lambda value: value is None)


class ProfileRenewable(ProfileDevice, frozen=True):
    id: str
    bus: str
    available_mw: tuple[Nonnegative, ...]
    apparent_mva: Positive | None = Field(default=None, exclude_if=lambda value: value is None)
    reactive_limit_mvar: Nonnegative = Field(default=0.0, exclude_if=lambda value: value == 0)
    reactive_over_active: Nonnegative | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reactive_injection_only: bool = Field(default=False, exclude_if=lambda value: not value)


class ProfileStorage(ProfileDevice, frozen=True):
    id: str
    bus: str
    power_mw: Positive
    capacity_mwh: Positive
    initial_mwh: Nonnegative
    minimum_mwh: Nonnegative
    eta_charge: Efficiency
    eta_discharge: Efficiency
    apparent_mva: Positive | None = Field(default=None, exclude_if=lambda value: value is None)
    reactive_limit_mvar: Nonnegative = Field(default=0.0, exclude_if=lambda value: value == 0)
    terminal_mwh: Nonnegative | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def capacity(self) -> "ProfileStorage":
        if not self.minimum_mwh <= self.initial_mwh <= self.capacity_mwh or (
            self.terminal_mwh is not None
            and not self.minimum_mwh <= self.terminal_mwh <= self.capacity_mwh
        ):
            raise ValueError("initial or terminal storage state is outside its energy range")
        return self


class SvgPowerFactorControl(ProfileValue, frozen=True):
    """Installation-specific meter selection for standalone SVG regulation."""

    target: Efficiency
    meter_source: Literal["transformer", "equivalent", "unavailable"]
    branch_id: str | None = None
    bus_id: str | None = None

    @model_validator(mode="after")
    def meter_identity(self) -> "SvgPowerFactorControl":
        if self.meter_source == "unavailable":
            if self.branch_id is not None or self.bus_id is not None:
                raise ValueError("An unavailable meter cannot identify a branch terminal")
        elif not self.branch_id or not self.bus_id:
            raise ValueError("The SVG meter requires a branch and its low-voltage terminal")
        return self


class ProfileSvg(ProfileDevice, frozen=True):
    id: str
    bus: str
    s_mva: Positive
    low_mvar: FiniteFloat
    high_mvar: FiniteFloat
    startup_mvar: FiniteFloat | None = Field(default=None, exclude_if=lambda value: value is None)
    power_factor_control: SvgPowerFactorControl | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def capability(self) -> "ProfileSvg":
        if (
            not -self.s_mva <= self.low_mvar <= self.high_mvar <= self.s_mva
            or self.startup_mvar is not None
            and not self.low_mvar <= self.startup_mvar <= self.high_mvar
        ):
            raise ValueError("SVG limits or startup Q are outside converter capability")
        return self


class IsolatedBranch(ProfileValue, frozen=True):
    """Open branch with a disconnected endpoint outside the energized bus axis."""

    branch_id: str = Field(min_length=1)
    from_bus_id: str = Field(min_length=1)
    to_bus_id: str = Field(min_length=1)


class SingleFleetProfile(ProfileValue, frozen=True):
    local_rules: LocalOperatingRules | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    schema_version: Literal["single-fleet-profile-v1"] = "single-fleet-profile-v1"
    start: AwareDatetime
    step_minutes: Literal[15] = 15
    network: dict[str, JsonValue]
    excluded_bus_ids: tuple[str, ...] = ()
    isolated_branches: tuple[IsolatedBranch, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    wind: tuple[ProfileRenewable, ...] = ()
    pv: tuple[ProfileRenewable, ...] = ()
    storage: tuple[ProfileStorage, ...] = ()
    svg: tuple[ProfileSvg, ...] = ()
    p_load_mw: tuple[tuple[Nonnegative, ...], ...]
    q_load_mvar: tuple[tuple[FiniteFloat, ...], ...]
    purchase_price: Annotated[tuple[Nonnegative, ...], Field(min_length=1, max_length=96)]
    min_voltage_pu: Positive
    max_voltage_pu: Positive
    pcc_max_mw: Positive
    pcc_min_mw: Nonnegative = Field(default=0.0, exclude_if=lambda value: value == 0)
    min_power_factor: Efficiency
    daily_power_factor_lines: tuple[DailyPowerFactorLine, ...] = Field(
        default=(),
        exclude_if=lambda value: not value,
    )
    storage_throughput_cny_per_mwh: Nonnegative
    assumptions: dict[str, str] = {}
    safe_start: bool = Field(default=False, exclude_if=lambda value: not value)
    forecast_interpolation: Literal["hold", "linear"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    terminal_energy_tolerance_mwh: Nonnegative = Field(
        default=1e-6, exclude_if=lambda value: value == 1e-6
    )
    rolling_horizon_intervals: int | None = Field(
        default=None, ge=1, le=96, exclude_if=lambda value: value is None
    )

    @property
    def curve_interpolation(self) -> Literal["hold", "linear"]:
        # Earlier recipe exports carried safe_start as their only recipe marker.
        return self.forecast_interpolation or ("linear" if self.safe_start else "hold")

    @property
    def periods(self) -> int:
        return len(self.purchase_price)

    @model_validator(mode="after")
    def axes(self) -> "SingleFleetProfile":
        network_branches = self.network.get("branches", [])
        network_buses = self.network.get("buses", [])
        if not isinstance(network_branches, list) or not isinstance(network_buses, list):
            raise ValueError("fleet network buses and branches must be arrays")
        branches = {
            key: branch
            for branch in network_branches
            if isinstance(branch, dict) and isinstance(key := branch.get("branch_id"), str)
        }
        isolated: dict[str, dict[str, JsonValue]] = {}
        excluded = set(self.excluded_bus_ids)
        active = {
            key
            for bus in network_buses
            if isinstance(bus, dict) and isinstance(key := bus.get("bus_id"), str)
        }
        for stub in self.isolated_branches:
            ends = {stub.from_bus_id, stub.to_bus_id}
            if (
                stub.branch_id in branches
                or stub.branch_id in isolated
                or len(ends) != 2
                or len(ends & excluded) != 1
                or len(ends & active) != 1
                or ends & excluded & active
            ):
                raise ValueError(
                    "an isolated branch needs a distinct ID and a disconnected endpoint"
                )
            isolated[stub.branch_id] = {
                "from_bus_id": stub.from_bus_id,
                "to_bus_id": stub.to_bus_id,
            }
        if len({line.branch_id for line in self.daily_power_factor_lines}) != len(
            self.daily_power_factor_lines
        ):
            raise ValueError("duplicate daily power-factor line")
        if self.daily_power_factor_lines and (self.start.second or self.start.microsecond):
            raise ValueError("daily power-factor metering needs a minute-aligned start")
        allocated: dict[tuple[str, str], float] = {}
        for line in self.daily_power_factor_lines:
            branch = branches.get(line.flow_branch_id) or isolated.get(line.flow_branch_id)
            if branch is None or line.station_bus not in (
                branch.get("from_bus_id"),
                branch.get("to_bus_id"),
            ):
                raise ValueError("daily power-factor meter must reference a branch terminal")
            if line.parallel_meter and (
                line.branch_id in branches
                or line.branch_id in isolated
                or line.flow_branch_id in isolated
            ):
                raise ValueError("an equivalent circuit meter needs a distinct physical circuit ID")
            terminal = (line.flow_branch_id, line.station_bus)
            allocated[terminal] = allocated.get(terminal, 0.0) + (
                line.parallel_meter.power_fraction if line.parallel_meter else 1.0
            )
            if allocated[terminal] > 1 + 1e-12:
                raise ValueError("line meters allocate more than the terminal power")
        for device in self.svg:
            control = device.power_factor_control
            if control is not None and control.branch_id is not None:
                branch = branches.get(control.branch_id)
                if branch is None or control.bus_id not in (
                    branch.get("from_bus_id"),
                    branch.get("to_bus_id"),
                ):
                    raise ValueError(
                        "SVG control meter must reference a branch terminal in the fleet network"
                    )
        if self.local_rules:
            storage = {d.id: d for d in self.storage}
            slots = (
                96
                if self.local_rules.storage_schedule_clock == "daily_utc_plus_8"
                else self.periods
            )
            for key, row in self.local_rules.storage_schedule_mw.items():
                if (
                    key not in storage
                    or len(row) != slots
                    or any(abs(p) > storage[key].power_mw for p in row)
                ):
                    raise ValueError("储能运行表须匹配设备、算例时段和额定功率")
        ids = [d.id for d in (*self.wind, *self.pv, *self.storage, *self.svg)]
        if (
            len(set(ids)) != len(ids)
            or len(set(self.excluded_bus_ids)) != len(self.excluded_bus_ids)
            or len(self.p_load_mw) != self.periods
            or len(self.q_load_mvar) != self.periods
            or any(len(r.available_mw) != self.periods for r in (*self.wind, *self.pv))
            or not self.min_voltage_pu <= 1 <= self.max_voltage_pu
            or self.pcc_min_mw > self.pcc_max_mw
        ):
            raise ValueError("inconsistent profile clock, device identity or voltage limits")
        return self
