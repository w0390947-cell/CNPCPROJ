"""Inputs and solution of the balanced, fixed-topology interval dispatch."""

from dataclasses import dataclass
from math import isfinite
from typing import Literal

from .contracts_clock import IntervalClock
from .contracts_pq import PQPlanningWitness

PURCHASE_ENERGY_TOLERANCE_MWH = 1e-6
SingleEconomicObjective = Literal["cost", "purchased_energy"]


class IntervalNoSolution(ValueError):
    """Solver termination without a candidate for this particular planning model."""

    def __init__(self, status: str) -> None:
        super().__init__(f"interval dispatch returned no solution ({status})")
        self.status = status


class UncertifiedIntervalPlan(ValueError):
    """Planning stopped without a schedule that passed independent replay."""

    def __init__(self, message: str, *, ac_assessed: bool = True, budget_exhausted: bool = False) -> None:
        super().__init__(message)
        self.ac_assessed = ac_assessed
        self.budget_exhausted = budget_exhausted


@dataclass(frozen=True)
class IntervalStorage:
    id: str
    bus: str
    power_mw: float
    minimum_mwh: float
    capacity_mwh: float
    initial_mwh: float
    eta_charge: float
    eta_discharge: float
    terminal_mwh: float | None = None
    apparent_mva: float | None = None
    reactive_limit_mvar: float = 0.0
    # Remaining-horizon reachability envelope at an intermediate rolling boundary.
    reachable_mwh: tuple[float, float] | None = None

    def terminal_bounds(self, tolerance: float) -> tuple[float, float] | None:
        if self.reachable_mwh is not None:
            return self.reachable_mwh
        if self.terminal_mwh is None:
            return None
        return (max(self.minimum_mwh, self.terminal_mwh - tolerance),
                min(self.capacity_mwh, self.terminal_mwh + tolerance))


@dataclass(frozen=True)
class IntervalRenewable:
    id: str
    bus: str
    available_mw: tuple[float, ...]
    apparent_mva: float | None = None
    reactive_limit_mvar: float = 0.0
    reactive_over_active: float | None = None
    reactive_injection_only: bool = False


@dataclass(frozen=True)
class IntervalSvg:
    id: str
    bus: str
    min_mvar: float
    max_mvar: float
    apparent_mva: float


@dataclass(frozen=True)
class IntervalBranch:
    """Oriented branch and optional station import planning limits in MW."""

    parent: str
    child: str
    r_pu: float
    x_pu: float
    tap_ratio: float
    s_max_mva: float
    minimum_receiving_mw: float | None = None
    minimum_parent_import_mw: float | None = None

    def __post_init__(self) -> None:
        minimum = self.minimum_receiving_mw
        if minimum is not None and (
            not isfinite(minimum) or not 0 <= minimum <= self.s_max_mva
        ):
            raise ValueError(
                "branch receiving minimum must fit its apparent-power rating"
            )
        parent = self.minimum_parent_import_mw
        if parent is not None and (not isfinite(parent) or not 0 <= parent <= self.s_max_mva):
            raise ValueError("parent import minimum must fit its apparent-power rating")
        if parent is not None and minimum is not None:
            raise ValueError("a branch must specify a single import terminal")


@dataclass(frozen=True)
class IntervalPccTarget:
    p_mw: float
    q_mvar: float
    p_band_mw: float = 0.0
    q_band_mvar: float = 0.0
    # None applies the target to the entire supplied planning window.
    periods: int | None = None

    def applies(self, period: int) -> bool:
        return self.periods is None or period < self.periods


@dataclass(frozen=True)
class IntervalLoadMargin:
    p_mw: float
    q_mvar: float


@dataclass(frozen=True)
class LoadDeviation:
    p_low_mw: float
    p_high_mw: float
    q_low_mvar: float
    q_high_mvar: float


@dataclass(frozen=True)
class IntervalLoadPoint:
    p_mw: tuple[float, ...]
    q_mvar: tuple[float, ...]


@dataclass(frozen=True)
class IntervalNetworkReserve:
    """Inward planning offsets. The independent AC authority retains the original limits."""

    import_low_mw: float = 0.0
    import_high_mw: float = 0.0
    pf_positive_mvar: float = 0.0
    pf_negative_mvar: float = 0.0
    voltage_low_pu: tuple[float, ...] = ()
    voltage_high_pu: tuple[float, ...] = ()
    branch_mva: tuple[float, ...] = ()
    load_scenarios: tuple[IntervalLoadPoint, ...] = ()


@dataclass(frozen=True)
class StorageEnergyCheckpoint:
    storage_id: str
    minute: int
    low_mwh: float
    high_mwh: float


@dataclass(frozen=True)
class IntervalDispatchInput:
    buses: tuple[str, ...]
    pcc: str
    base_mva: float
    branches: tuple[IntervalBranch, ...]
    storage: tuple[IntervalStorage, ...]
    renewables: tuple[IntervalRenewable, ...]
    p_load_mw: tuple[tuple[float, ...], ...]
    q_load_mvar: tuple[tuple[float, ...], ...]
    purchase_price: tuple[float, ...]
    step_minutes: int
    min_voltage_pu: float
    max_voltage_pu: float
    pcc_max_mw: float
    min_power_factor: float
    storage_throughput_price: float
    solver_seconds: float
    svgs: tuple[IntervalSvg, ...] = ()
    pcc_min_mw: float = 0.0
    pcc_target: IntervalPccTarget | None = None
    shunt_q_mvar: tuple[float, ...] = ()
    load_margin: tuple[IntervalLoadMargin, ...] = ()
    pf_headroom_mvar: tuple[float, ...] = ()
    network_reserve: tuple[IntervalNetworkReserve, ...] = ()
    terminal_energy_tolerance_mwh: float = 0.0
    storage_checkpoints: tuple[StorageEnergyCheckpoint, ...] = ()
    elapsed_first: int = 0
    enforce_power_factor: bool = True
    minimize_purchased_energy: bool = False
    purchase_energy_limit_mwh: float | None = None

    @property
    def clock(self) -> IntervalClock:
        return IntervalClock(self.step_minutes, self.elapsed_first)


@dataclass(frozen=True)
class IntervalDispatchSolution:
    status: str
    objective_cny: float
    relative_gap: float
    pcc_p_mw: tuple[float, ...]
    pcc_q_mvar: tuple[float, ...]
    wind_pv_mw: dict[str, tuple[float, ...]]
    storage_charge_mw: dict[str, tuple[float, ...]]
    storage_discharge_mw: dict[str, tuple[float, ...]]
    storage_energy_mwh: dict[str, tuple[float, ...]]
    resource_q_mvar: dict[str, tuple[float, ...]]
    pq_witness: PQPlanningWitness | None = None
    objective_lower_bound_cny: float | None = None
    objective_mwh: float | None = None
    objective_lower_bound_mwh: float | None = None


@dataclass(frozen=True)
class ClusterIntervalObjective:
    mode: Literal["cost", "voltage", "loss"] = "cost"
    voltage_budget_pu2: float | None = None

    def __post_init__(self) -> None:
        budget = self.voltage_budget_pu2
        if self.mode not in ("cost", "voltage", "loss") or (
            budget is not None and (self.mode != "loss" or not isfinite(budget) or budget <= 0)
        ):
            raise ValueError("voltage budget must be positive and applies to loss minimization")


@dataclass(frozen=True)
class RegionalLossVoltageOption:
    """Nominal loss and voltage contribution of one complete regional command."""

    loss_mwh: float
    voltage_deviation_pu2_bus_hours: float


@dataclass(frozen=True)
class ClusterIntervalDispatchInput:
    """Regional PCC demand and aggregate limits on one common interval clock."""

    regions: tuple[tuple[str, IntervalDispatchInput], ...]
    pcc_max_mw: float
    min_power_factor: float
    solver_seconds: float
    pf_headroom_mvar: tuple[float, ...] = ()
    network_reserve: tuple[IntervalNetworkReserve, ...] = ()
    objective: ClusterIntervalObjective = ClusterIntervalObjective()


@dataclass(frozen=True)
class ClusterIntervalDispatchSolution:
    status: str
    objective_cny: float
    relative_gap: float
    regions: dict[str, IntervalDispatchSolution]
