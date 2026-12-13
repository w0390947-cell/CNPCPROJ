"""ADMM协调层使用的凸区域控制器和集群投影器。

该层有意不包含储能充放电二进制变量，以保持标准ADMM子问题的凸性。
ADMM收敛后的P/Q参考再交给独立MISOCP区域控制器落实。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from math import acos, cos, pi, sin, tan
from typing import Protocol, cast

import cvxpy as cp
import numpy as np
from numpy.typing import NDArray
from scipy.sparse import coo_matrix  # pyright: ignore[reportMissingTypeStubs]

from ...resources.api import renewable_active_power_limits
from ..application import account_renewable, evaluate_economics
from ..application_network_calibration import coordination_shunt_injection
from ..application_storage_reachability import storage_reachability_rows
from ..contracts import (
    CoordinationNetworkCalibration,
    CostRates,
    DispatchCapabilities,
    RegionalNetworkCandidate,
)
from ..contracts_coordination import ADMMConfig, CoordinationSignal, RegionalSchedule
from ..contracts_numerical import MicrogridData, ProjectCase, ResolvePlanningNetwork
from .cvxpy_solver import (
    solve_convex_problem as _solve_problem,
)


class _CvXOperations(Protocol):
    def sum(self, value: cp.Expression) -> cp.Expression: ...

    def sum_squares(self, value: cp.Expression) -> cp.Expression: ...

    def diff(self, value: cp.Expression) -> cp.Expression: ...

    def abs(self, value: cp.Expression) -> cp.Expression: ...

    def hstack(self, values: Sequence[cp.Expression]) -> cp.Expression: ...

    def vstack(self, values: Sequence[cp.Expression]) -> cp.Expression: ...


class _SparseMatrix(Protocol):
    def tocsr(self) -> _SparseMatrix: ...

    def __matmul__(self, value: cp.Expression) -> cp.Expression: ...


_Coordinates = tuple[list[float], tuple[list[int], list[int]]]


class _CoordinateMatrix(Protocol):
    def __call__(self, entries: _Coordinates, *, shape: tuple[int, int]) -> _SparseMatrix: ...


# The installed SciPy and CVXPY stubs omit parts of these expression APIs.
_cvx = cast(_CvXOperations, cp)
_coordinate_matrix = cast(_CoordinateMatrix, coo_matrix)


def _capacity_polygon(
    p_mw: cp.Expression, q_mvar: cp.Expression, s_mva: float, sides: int
) -> list[cp.Constraint]:
    """Same inscribed MVA envelope as regional MISOCP; see ADR 0023.

    These are SDK constraints, not a second definition of device capability.
    Resource-specific policy/absolute limits are read from MicrogridData.
    """
    return [
        cos(2 * pi * k / sides) * p_mw + sin(2 * pi * k / sides) * q_mvar <= s_mva * cos(pi / sides)
        for k in range(sides)
    ]


class RegionalConvexController:
    """一个只掌握本地数据的区域凸优化控制器。"""

    def __init__(
        self,
        case: ProjectCase,
        microgrid: MicrogridData,
        config: ADMMConfig,
        loss_calibration: CoordinationNetworkCalibration | Mapping[str, np.ndarray] | None = None,
        p_grid_security_floor_mw: np.ndarray | None = None,
        capabilities: DispatchCapabilities | None = None,
        network_candidate: RegionalNetworkCandidate | None = None,
        *,
        resolve_network: ResolvePlanningNetwork,
    ) -> None:
        self._resolve_network = resolve_network
        if case.joint_pq_plans:
            raise ValueError("joint single P/Q planning requires the MISOCP backend")
        self.case = case
        self.microgrid = microgrid
        self.config = config
        self.capabilities = capabilities or DispatchCapabilities()
        self.network_candidate = network_candidate
        self.T = len(case.time_hours)
        self.reactive_rhs: cp.Parameter | None = None
        self.loss_calibration = loss_calibration
        fixed_floor = max(
            microgrid.p_grid_min_mw,
            case.assumptions.no_reverse_margin_mw,
        )
        self.p_grid_security_floor_mw = np.asarray(
            p_grid_security_floor_mw
            if p_grid_security_floor_mw is not None
            else np.full(self.T, fixed_floor),
            dtype=float,
        )
        if self.p_grid_security_floor_mw.shape != (self.T,):
            raise ValueError(f"{microgrid.name} security floor must contain {self.T} time steps")
        self._build_problem()

    def _build_problem(self) -> None:
        mg = self.microgrid
        case = self.case
        a = case.assumptions
        T = self.T
        self.z_p = cp.Parameter(T)
        self.z_q = cp.Parameter(T)
        self.u_p = cp.Parameter(T)
        self.u_q = cp.Parameter(T)

        self.p_grid = cp.Variable(T, name=f"{mg.name}_p_grid")
        self.q_grid = cp.Variable(T, name=f"{mg.name}_q_grid")
        self.p_renew = cp.Variable(T, name=f"{mg.name}_p_renew")
        self.p_charge = cp.Variable(T, nonneg=True, name=f"{mg.name}_p_charge")
        self.p_discharge = cp.Variable(T, nonneg=True, name=f"{mg.name}_p_discharge")
        self.energy = cp.Variable(T + 1, name=f"{mg.name}_energy")
        self.q_support = cp.Variable(T, name=f"{mg.name}_q_support")
        self.network_enabled = self.config.network_model == "branch-flow-socp-v1"
        self.network_load_p = {b: cp.Parameter(T) for b in mg.buses}
        self.network_load_q = {b: cp.Parameter(T) for b in mg.buses}
        self.network_loss: cp.Expression = cp.Constant(np.zeros(T))
        self.network_cost: cp.Expression = cp.Constant(0.0)

        self.p_demand = cp.Parameter(T)
        self.q_demand = cp.Parameter(T)
        self.security_floor = cp.Parameter(T)
        self.renewable_limit = cp.Parameter(T, nonneg=True)
        self.price = cp.Parameter(T)
        self.initial_energy = cp.Parameter()
        self.terminal_energy = cp.Parameter()
        self.terminal_lower = cp.Parameter()
        self.terminal_upper = cp.Parameter()
        self.reserve_energy_floor = cp.Parameter(T + 1)
        self.reserve_energy_ceiling = cp.Parameter(T + 1)
        self.reserve_power_minimum = cp.Parameter(T)
        self.reserve_power_maximum = cp.Parameter(T)
        self.wind_limits = {bus: cp.Parameter(T, nonneg=True) for bus in mg.wind_available_mw}
        self.pv_limits = {bus: cp.Parameter(T, nonneg=True) for bus in mg.pv_available_mw}
        self.update_window(case, mg, self.loss_calibration, self.p_grid_security_floor_mw)
        st = mg.storage
        pf_tan = tan(acos(a.pf_dispatch_target))
        constraints: list[cp.Constraint] = [
            self.p_grid >= self.security_floor,
            self.p_grid <= mg.p_grid_max_mw,
            self.q_grid <= pf_tan * (self.p_grid - self.security_floor),
            -self.q_grid <= pf_tan * (self.p_grid - self.security_floor),
            self.p_renew >= 0.0,
            self.p_renew <= self.renewable_limit,
            self.p_charge <= (st.p_max_mw if self.capabilities.storage_enabled else 0.0),
            self.p_discharge <= (st.p_max_mw if self.capabilities.storage_enabled else 0.0),
            self.energy[0] == self.initial_energy,
            self.energy >= st.e_min_mwh,
            self.energy <= st.e_max_mwh,
            self.energy >= self.reserve_energy_floor,
            self.energy <= self.reserve_energy_ceiling,
            self.p_discharge - self.p_charge >= self.reserve_power_minimum,
            self.p_discharge - self.p_charge <= self.reserve_power_maximum,
            self.energy[T] >= self.terminal_lower,
            self.energy[T] <= self.terminal_upper,
        ]
        if not self.network_enabled:
            constraints.extend(
                [
                    self.p_grid + self.p_renew + self.p_discharge - self.p_charge == self.p_demand,
                    self.q_grid + self.q_support == self.q_demand,
                ]
            )
        if self.network_candidate is not None:
            constraints.extend(
                [
                    self.p_grid == np.asarray(self.network_candidate.p_mw),
                    self.q_grid == np.asarray(self.network_candidate.q_mvar),
                ]
            )
        reachability = (
            case.storage_reachability.get(mg.name) if self.capabilities.storage_enabled else None
        )
        if reachability is not None:
            power = self.p_discharge - self.p_charge
            for row in storage_reachability_rows(reachability):
                previous = power[row.time_index - 1] if row.previous_coefficient else 0.0
                constraints.append(
                    row.coefficient * power[row.time_index] + row.previous_coefficient * previous
                    <= row.upper
                )
        self._build_resources(constraints)

    def update_window(
        self,
        case: ProjectCase,
        microgrid: MicrogridData,
        loss_calibration: CoordinationNetworkCalibration | Mapping[str, np.ndarray] | None,
        security_floor: np.ndarray,
    ) -> None:
        """Refresh owned data; caller must verify structural compatibility first."""
        mg, T, a = microgrid, self.T, case.assumptions
        if len(case.time_hours) != T or security_floor.shape != (T,):
            raise ValueError("coordination window dimensions changed")
        if case.storage_reachability.get(mg.name) != self.case.storage_reachability.get(mg.name):
            raise ValueError("changed storage reachability requires a rebuilt controller")
        self.case, self.microgrid = case, microgrid
        self.loss_calibration = loss_calibration
        for bus in mg.buses:
            self.network_load_p[bus].value = np.array(mg.load_p_mw[bus], copy=True)
            self.network_load_q[bus].value = np.array(mg.load_q_mvar[bus], copy=True)
        self.p_grid_security_floor_mw = np.array(security_floor, dtype=float, copy=True)

        load_p = np.sum(
            np.vstack(cast(list[NDArray[np.float64]], list(mg.load_p_mw.values()))), axis=0
        )
        load_q = np.sum(
            np.vstack(cast(list[NDArray[np.float64]], list(mg.load_q_mvar.values()))), axis=0
        )
        wind = sum(cast(Iterable[NDArray[np.float64]], mg.wind_available_mw.values()), np.zeros(T))
        pv = sum(cast(Iterable[NDArray[np.float64]], mg.pv_available_mw.values()), np.zeros(T))
        renewable_available = wind + pv
        wind_limits = renewable_active_power_limits(
            mg.wind_available_mw,
            mg.wind_capacity_mw,
            T,
            label=f"{mg.name}:wind",
        )
        pv_limits = renewable_active_power_limits(
            mg.pv_available_mw,
            mg.pv_capacity_mw,
            T,
            label=f"{mg.name}:pv",
        )
        renewable_limit = sum(wind_limits.values(), np.zeros(T)) + sum(
            pv_limits.values(),
            np.zeros(T),
        )
        self.raw_renewable_available_mw = renewable_available.copy()
        self.renewable_available_mw = renewable_limit.copy()
        # Network calibration holds reference-voltage injections fixed to retain
        # convexity. It is not an exact network model; see ADR 0037.
        network = self._resolve_network(mg)
        calibration = (
            self.loss_calibration
            if isinstance(self.loss_calibration, CoordinationNetworkCalibration)
            else None
        )
        shunt_q: NDArray[np.float64] = (
            np.zeros(T)
            if self.network_enabled
            else np.asarray(
                coordination_shunt_injection(
                    calibration,
                    current_nominal_mvar_by_bus=network.shunt_q_nominal_mvar_by_bus,
                    steps=T,
                ),
                dtype=np.float64,
            )
        )
        p_loss_allowance: NDArray[np.float64]
        q_loss_allowance: NDArray[np.float64]
        if self.loss_calibration is None:
            p_loss_allowance = 0.008 * load_p
            q_loss_allowance = 0.005 * load_q
        elif isinstance(self.loss_calibration, CoordinationNetworkCalibration):
            p_loss_allowance = np.asarray(self.loss_calibration.p_loss_mw, dtype=np.float64)
            q_loss_allowance = np.asarray(self.loss_calibration.q_loss_mvar, dtype=np.float64)
        else:
            p_loss_allowance = np.asarray(self.loss_calibration["p_loss_mw"], dtype=np.float64)
            q_loss_allowance = np.asarray(self.loss_calibration["q_loss_mvar"], dtype=np.float64)
            if p_loss_allowance.shape != (T,) or q_loss_allowance.shape != (T,):
                raise ValueError(f"{mg.name} loss calibration must contain {T} time steps")
            if not np.isfinite(p_loss_allowance).all() or not np.isfinite(q_loss_allowance).all():
                raise ValueError(f"{mg.name} loss calibration must be finite")
            if np.min(p_loss_allowance) < -1e-9 or np.min(q_loss_allowance) < -1e-9:
                raise ValueError(f"{mg.name} loss calibration must be nonnegative")
        self.p_loss_allowance_mw = p_loss_allowance.copy()
        self.fixed_shunt_q_mvar: NDArray[np.float64] = np.array(
            shunt_q, dtype=np.float64, copy=True
        )
        self.p_demand.value = load_p + p_loss_allowance
        self.q_demand.value = load_q + q_loss_allowance - shunt_q
        self.security_floor.value = self.p_grid_security_floor_mw.copy()
        self.renewable_limit.value = renewable_limit.copy()
        self.price.value = np.array(case.price_cny_per_mwh, dtype=float, copy=True)
        self.initial_energy.value = mg.storage.e_initial_mwh
        self.terminal_energy.value = mg.storage.terminal_energy_mwh
        terminal = case.storage_window_targets.get(mg.name)
        self.terminal_lower.value = (
            (
                terminal.minimum_mwh
                if terminal is not None
                else mg.storage.terminal_energy_mwh - a.terminal_energy_tolerance_mwh
            )
            if self.capabilities.storage_enabled
            else mg.storage.e_initial_mwh
        )
        self.terminal_upper.value = (
            (
                terminal.maximum_mwh
                if terminal is not None
                else mg.storage.terminal_energy_mwh + a.terminal_energy_tolerance_mwh
            )
            if self.capabilities.storage_enabled
            else mg.storage.e_initial_mwh
        )
        if self.reactive_rhs is not None:
            self.reactive_rhs.value = np.array([row.upper for row in case.reactive_plans[mg.name]])
        reserve = case.storage_reserves.get(mg.name) if self.capabilities.storage_enabled else None
        self.reserve_energy_floor.value = (
            np.array(reserve.energy_floor_mwh) if reserve else np.full(T + 1, mg.storage.e_min_mwh)
        )
        self.reserve_energy_ceiling.value = (
            np.array(reserve.energy_ceiling_mwh)
            if reserve
            else np.full(T + 1, mg.storage.e_max_mwh)
        )
        self.reserve_power_minimum.value = (
            np.array(reserve.minimum_power_mw) if reserve else np.full(T, -mg.storage.p_max_mw)
        )
        self.reserve_power_maximum.value = (
            np.array(reserve.maximum_power_mw) if reserve else np.full(T, mg.storage.p_max_mw)
        )
        for bus, parameter in self.wind_limits.items():
            parameter.value = wind_limits[bus].copy()
        for bus, parameter in self.pv_limits.items():
            parameter.value = pv_limits[bus].copy()

    def _build_resources(self, constraints: list[cp.Constraint]) -> None:
        mg, a, T = self.microgrid, self.case.assumptions, self.T
        st = mg.storage
        # Preserve individual P/Q decisions: curtailing wind also reduces kP.
        # Forecast availability is only a P upper bound, never a fixed Q budget.
        self.p_wind: dict[str, cp.Variable] = {}
        self.q_wind: dict[str, cp.Variable] = {}
        self.p_pv: dict[str, cp.Variable] = {}
        self.q_pv: dict[str, cp.Variable] = {}
        for bus, available in self.wind_limits.items():
            p = cp.Variable(T, nonneg=True, name=f"{mg.name}_wind_p_{bus}")
            q = cp.Variable(T, name=f"{mg.name}_wind_q_{bus}")
            self.p_wind[bus], self.q_wind[bus] = p, q
            capability = mg.wind_reactive_capability(bus)
            constraints.extend(
                [
                    p <= available,
                    q >= -capability.absolute_limit_mvar,
                    q <= capability.absolute_limit_mvar,
                ]
            )
            if capability.q_abs_over_p_max is not None:
                constraints.extend(
                    [
                        q <= capability.q_abs_over_p_max * p,
                        -q <= capability.q_abs_over_p_max * p,
                    ]
                )
            constraints.extend(_capacity_polygon(p, q, capability.s_max_mva, a.polygon_sides))
        for bus, available in self.pv_limits.items():
            p = cp.Variable(T, nonneg=True, name=f"{mg.name}_pv_p_{bus}")
            q = cp.Variable(T, name=f"{mg.name}_pv_q_{bus}")
            self.p_pv[bus], self.q_pv[bus] = p, q
            constraints.append(p <= available)
            if not mg.pv_can_control_reactive(bus):
                constraints.append(q == 0)
            constraints.extend(_capacity_polygon(p, q, mg.pv_capacity_mva[bus], a.polygon_sides))

        self.q_storage = cp.Variable(T, name=f"{mg.name}_storage_q")
        if not self.capabilities.storage_enabled or not mg.storage_reactive_enabled:
            constraints.append(self.q_storage == 0)
        if self.capabilities.storage_enabled:
            # Convex hull of the execution layer's charge/discharge gates.
            constraints.append(self.p_charge + self.p_discharge <= st.p_max_mw)
            constraints.extend(
                _capacity_polygon(
                    self.p_discharge - self.p_charge,
                    self.q_storage,
                    st.s_max_mva,
                    a.polygon_sides,
                )
            )
            # Hold Q fixed while deploying either active reserve direction.
            for offset in (
                st.p_max_mw - self.reserve_power_maximum,
                -st.p_max_mw - self.reserve_power_minimum,
            ):
                constraints.extend(
                    _capacity_polygon(
                        self.p_discharge - self.p_charge + offset,
                        self.q_storage,
                        st.s_max_mva,
                        a.polygon_sides,
                    )
                )
        self.q_svg = cp.Variable(T, name=f"{mg.name}_svg_q")
        svg = mg.svg_capability()
        constraints.extend(
            [
                self.q_svg >= svg.effective_q_min_mvar,
                self.q_svg <= svg.effective_q_max_mvar,
                self.p_renew
                == sum(
                    (*self.p_wind.values(), *self.p_pv.values()),
                    cp.Constant(np.zeros(T)),
                ),
                self.q_support
                == self.q_svg
                + self.q_storage
                + sum(
                    (*self.q_wind.values(), *self.q_pv.values()),
                    cp.Constant(np.zeros(T)),
                ),
            ]
        )
        rows = self.case.reactive_plans.get(mg.name, ())
        if rows:
            active: dict[str, cp.Expression] = {
                **{mg.resource_id("wind", b): v for b, v in self.p_wind.items()},
                **{mg.resource_id("pv", b): v for b, v in self.p_pv.items()},
                mg.resource_id("storage", st.bus): self.p_discharge - self.p_charge,
                mg.resource_id("svg", mg.svg_bus): cp.Constant(np.zeros(T)),
            }
            reactive: dict[str, cp.Expression] = {
                **{mg.resource_id("wind", b): v for b, v in self.q_wind.items()},
                **{mg.resource_id("pv", b): v for b, v in self.q_pv.items()},
                mg.resource_id("storage", st.bus): self.q_storage,
                mg.resource_id("svg", mg.svg_bus): self.q_svg,
            }
            self.reactive_rhs = cp.Parameter(len(rows), value=np.array([row.upper for row in rows]))
            ids = tuple(active)
            offsets = {rid: i * 2 * T for i, rid in enumerate(ids)}
            row_indices: list[int] = []
            column_indices: list[int] = []
            coefficients: list[float] = []
            for i, row in enumerate(rows):
                offset, t = offsets[row.resource_id], row.time_index
                for column, value in (
                    (offset + t, row.p_coefficient),
                    (offset + T + t, row.q_coefficient),
                    (offset + T + t - 1, row.previous_q_coefficient),
                ):
                    if value:
                        row_indices.append(i)
                        column_indices.append(column)
                        coefficients.append(value)
            matrix = _coordinate_matrix(
                (coefficients, (row_indices, column_indices)),
                shape=(len(rows), 2 * len(ids) * T),
            ).tocsr()
            variables = _cvx.hstack(
                [value for rid in ids for value in (active[rid], reactive[rid])]
            )
            constraints.append(matrix @ variables <= self.reactive_rhs)
        if not self.capabilities.storage_enabled:
            constraints.append(self.energy == self.initial_energy)
        reachability = (
            self.case.storage_reachability.get(mg.name)
            if self.capabilities.storage_enabled
            else None
        )
        for t in range(T):
            first_half = reachability.execution_minutes / 120 if reachability is not None else 0.0
            if reachability is not None and t == 0 and reachability.initial_power_mw is None:
                first_half = 0.0
            previous = 0.0
            if first_half:
                if t:
                    previous = (
                        st.eta_charge * self.p_charge[t - 1]
                        - self.p_discharge[t - 1] / st.eta_discharge
                    )
                else:
                    assert reachability is not None and reachability.initial_power_mw is not None
                    p0 = reachability.initial_power_mw
                    previous = -p0 / st.eta_discharge if p0 >= 0 else -p0 * st.eta_charge
            # Convex reference relaxation; crossing-zero ramps and exclusivity
            # are independently checked in the physical regional realization.
            constraints.append(
                self.energy[t + 1]
                == self.energy[t]
                + (st.eta_charge * self.p_charge[t] - self.p_discharge[t] / st.eta_discharge)
                * (a.dt_hours - first_half)
                + first_half * previous
            )

        if self.network_enabled:
            self._build_network(constraints)
        local_cost = (
            _cvx.sum(cp.multiply(self.price * a.dt_hours, self.p_grid))
            + a.curtailment_cost_cny_per_mwh
            * a.dt_hours
            * _cvx.sum(self.renewable_limit - self.p_renew)
            + a.storage_degradation_cny_per_mwh
            * a.dt_hours
            * _cvx.sum(self.p_charge + self.p_discharge)
            + (
                self.config.local_ramp_regularization * _cvx.sum_squares(_cvx.diff(self.p_grid))
                if T > 1
                else 0.0
            )
            + self.config.local_q_regularization * _cvx.sum_squares(self.q_support)
            + self.network_cost
        )
        augmented = (
            0.5
            * self.config.rho
            * (
                _cvx.sum_squares(self.p_grid - self.z_p + self.u_p)
                + _cvx.sum_squares(self.q_grid - self.z_q + self.u_q)
            )
        )
        self.local_cost_expression = local_cost
        self.problem = cp.Problem(cp.Minimize(local_cost + augmented), constraints)
        self.autonomous_problem = cp.Problem(cp.Minimize(local_cost), constraints)
        if not self.problem.is_dpp() or not self.autonomous_problem.is_dpp():
            raise ValueError("regional parameterized model must be DPP")

    def _build_network(self, constraints: list[cp.Constraint]) -> None:
        """Branch-flow SOCP with the same two-ended thermal polygons as MISOCP.

        Storage modes and current equalities remain relaxed. These constraints
        inform coordination but never replace the independent AC adoption gate.
        See Network_Physical_Recovery.md and the cross-backend conservation tests.
        """
        mg, a, T = self.microgrid, self.case.assumptions, self.T
        network = self._resolve_network(mg)
        voltage = {b: cp.Variable(T, nonneg=True) for b in mg.buses}
        p_in: dict[str, cp.Expression] = {b: cp.Constant(np.zeros(T)) for b in mg.buses}
        q_in: dict[str, cp.Expression] = {
            b: network.shunt_q_nominal_mvar_by_bus[b] * voltage[b] for b in mg.buses
        }
        losses: list[cp.Expression] = []
        v_cost: list[cp.Expression] = []
        for bus in mg.buses:
            if bus == mg.pcc_bus:
                constraints.append(voltage[bus] == 1.0)
                p_in[bus] += self.p_grid
                q_in[bus] += self.q_grid
            else:
                constraints.extend(
                    [
                        voltage[bus] >= mg.voltage_min_pu**2,
                        voltage[bus] <= mg.voltage_max_pu**2,
                    ]
                )
            v_cost.append(_cvx.sum(_cvx.abs(voltage[bus] - 1.0)))
        for line in network.branches:
            p, q, ell = cp.Variable(T), cp.Variable(T), cp.Variable(T, nonneg=True)
            r, x = line.r_pu / mg.base_mva, line.x_pu / mg.base_mva
            parent_v = voltage[line.parent] / line.tap_ratio**2
            constraints.append(ell <= line.s_max_mva**2 * line.tap_ratio**2 / mg.voltage_min_pu**2)
            constraints.extend(_capacity_polygon(p, q, line.s_max_mva, a.polygon_sides))
            constraints.extend(
                _capacity_polygon(p - r * ell, q - x * ell, line.s_max_mva, a.polygon_sides)
            )
            # ||(2P,2Q,v-l)|| <= v+l is exactly P²+Q² <= vl.
            constraints.append(
                cp.SOC(parent_v + ell, _cvx.vstack([2 * p, 2 * q, parent_v - ell]), axis=0)
            )
            constraints.append(
                voltage[line.child] == parent_v - 2 * (r * p + x * q) + (r * r + x * x) * ell
            )
            p_in[line.parent] -= p
            q_in[line.parent] -= q
            p_in[line.child] += p - r * ell
            q_in[line.child] += q - x * ell
            losses.append(r * ell)
        for bus in mg.buses:
            for active, reactive in (
                (self.p_wind, self.q_wind),
                (self.p_pv, self.q_pv),
            ):
                if bus in active:
                    p_in[bus] += active[bus]
                    q_in[bus] += reactive[bus]
            if bus == mg.storage.bus:
                p_in[bus] += self.p_discharge - self.p_charge
                q_in[bus] += self.q_storage
            if bus == mg.svg_bus:
                q_in[bus] += self.q_svg
            constraints.extend(
                [
                    p_in[bus] == self.network_load_p[bus],
                    q_in[bus] == self.network_load_q[bus],
                ]
            )
        self.network_loss = sum(losses, cp.Constant(np.zeros(T)))
        self.network_cost = a.dt_hours * (
            a.loss_value_cny_per_mwh * _cvx.sum(self.network_loss)
            + a.voltage_deviation_cost_cny_per_pu2h * sum(v_cost, cp.Constant(0.0))
        )

    def solve(
        self, signal: CoordinationSignal | None, *, fallback: bool = False
    ) -> RegionalSchedule:
        if signal is None:
            problem = self.autonomous_problem
        else:
            self.z_p.value = signal.p_reference_mw
            self.z_q.value = signal.q_reference_mvar
            self.u_p.value = signal.dual_p
            self.u_q.value = signal.dual_q
            problem = self.problem
        _solve_problem(problem, self.config.solver)
        values = [
            self.p_grid.value,
            self.q_grid.value,
            self.p_renew.value,
            self.p_charge.value,
            self.p_discharge.value,
            self.energy.value,
            self.q_support.value,
        ]
        if any(value is None for value in values):
            raise RuntimeError(f"{self.microgrid.name} returned no convex solution")
        objective_value = self.local_cost_expression.value
        if objective_value is None:
            raise RuntimeError(f"{self.microgrid.name} returned no objective value")
        renewable_accounting = account_renewable(
            self.raw_renewable_available_mw,
            self.renewable_available_mw,
            np.asarray(self.p_renew.value, dtype=float),
        )
        a = self.case.assumptions
        economic_cost = evaluate_economics(
            price_cny_per_mwh=self.case.price_cny_per_mwh,
            import_mw=np.asarray(self.p_grid.value, dtype=float),
            curtailed_mw=renewable_accounting.curtailed_mw,
            charge_mw=np.asarray(self.p_charge.value, dtype=float),
            discharge_mw=np.asarray(self.p_discharge.value, dtype=float),
            loss_mw=np.asarray(self.network_loss.value, dtype=float)
            if self.network_enabled
            else self.p_loss_allowance_mw,
            dt_hours=a.dt_hours,
            rates=CostRates(
                a.curtailment_cost_cny_per_mwh,
                a.storage_degradation_cny_per_mwh,
                a.loss_value_cny_per_mwh,
            ),
        )
        return RegionalSchedule(
            name=self.microgrid.name,
            p_grid_mw=np.array(self.p_grid.value, dtype=float, copy=True),
            q_grid_mvar=np.array(self.q_grid.value, dtype=float, copy=True),
            renewable_used_mw=np.array(self.p_renew.value, dtype=float, copy=True),
            storage_charge_mw=np.array(self.p_charge.value, dtype=float, copy=True),
            storage_discharge_mw=np.array(self.p_discharge.value, dtype=float, copy=True),
            storage_energy_mwh=np.array(self.energy.value, dtype=float, copy=True),
            q_support_mvar=np.array(self.q_support.value, dtype=float, copy=True),
            local_objective_cny=float(np.array(objective_value).item()),
            status=str(problem.status),
            economic_cost=economic_cost,
            renewable_accounting=renewable_accounting,
            signal_iteration=signal.iteration if signal is not None else -1,
            used_fallback=fallback,
        )
