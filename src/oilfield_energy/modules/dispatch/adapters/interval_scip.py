"""SCIP branch-flow relaxation for interval dispatch with independent storage."""

from collections import defaultdict
from dataclasses import dataclass, replace
from math import acos, isfinite, tan
from time import monotonic

from pyscipopt import Expr, Model, Variable, quicksum
from pyscipopt.scip import Solution

from ..contracts import (
    ClusterIntervalDispatchInput,
    ClusterIntervalDispatchSolution,
    IntervalDispatchInput,
    IntervalDispatchSolution,
    IntervalLoadMargin,
    IntervalNetworkReserve,
    IntervalNoSolution,
)
from ..contracts_pq import PQPlanningInput
from .interval_conic_start import (
    CONIC_START,
    IntervalConicStart,
    Scalar,
    StorageModes,
    apparent_limit,
    solved_storage_modes,
)
from .interval_coordination import OfferRequest, RegionalOffer, coordinate_offers
from .interval_incumbent import IntervalIncumbent
from .interval_network import bind_load_balance, bind_network
from .interval_trace import IntervalTrace
from .joint_pq import JointPQVariables, StorageEndpoints, bind_joint_pq

SCIP_FEASIBILITY_TOLERANCE = 1e-8


def _validate_pf_headroom(values: tuple[float, ...], periods: int) -> None:
    if values and (len(values) != periods or any(not isfinite(x) or x < 0 for x in values)):
        raise ValueError("PF planning headroom must be nonnegative Mvar on the interval axis")


def _validate_reserve(
    rows: tuple[IntervalNetworkReserve, ...],
    periods: int,
    buses: int,
    branches: int,
) -> None:
    if rows and len(rows) != periods:
        raise ValueError("forecast reserve and planning clock differ")
    for row in rows:
        for point in row.load_scenarios:
            if (
                not buses
                or len(point.p_mw) != buses
                or len(point.q_mvar) != buses
                or any(not isfinite(value) for value in (*point.p_mw, *point.q_mvar))
            ):
                raise ValueError("forecast load scenario and bus axis differ")
        for axis, size in (
            (row.voltage_low_pu, buses),
            (row.voltage_high_pu, buses),
            (row.branch_mva, branches),
        ):
            if axis and len(axis) != size:
                raise ValueError("forecast reserve and network axis differ")
        if any(
            not isfinite(x) or x < 0
            for x in (
                row.import_low_mw,
                row.import_high_mw,
                row.pf_positive_mvar,
                row.pf_negative_mvar,
                *row.voltage_low_pu,
                *row.voltage_high_pu,
                *row.branch_mva,
            )
        ):
            raise ValueError("forecast reserve must be nonnegative and finite")


@dataclass
class _IntervalVariables:
    cost: Expr
    pcc_p: list[Variable]
    pcc_q: list[Variable]
    pcc_p_floor: list[Expr]
    pcc_q_floor: list[Expr]
    renewable: dict[str, list[Variable]]
    charge: dict[str, list[Variable]]
    discharge: dict[str, list[Variable]]
    energy: dict[str, list[Variable]]
    reactive: dict[str, list[Variable | float]]
    joint_pq: JointPQVariables | None
    loss_mwh: Expr
    voltage_deviation_bus_hours: Expr
    purchased_mwh: Expr | None


def _validate(inputs: IntervalDispatchInput) -> None:
    limit = inputs.purchase_energy_limit_mwh
    if inputs.minimize_purchased_energy or limit is not None:
        if inputs.pcc_min_mw < 0:
            raise ValueError("purchased-energy dispatch requires nonnegative planned imports")
        if limit is not None and (not isfinite(limit) or limit < 0):
            raise ValueError("invalid purchased-energy limit")
    n = len(inputs.purchase_price)
    _validate_pf_headroom(inputs.pf_headroom_mvar, n)
    _validate_reserve(inputs.network_reserve, n, len(inputs.buses), len(inputs.branches))
    devices = (*inputs.storage, *inputs.renewables, *inputs.svgs)
    buses = set(inputs.buses)
    if (
        not n
        or not 0 <= inputs.terminal_energy_tolerance_mwh < float("inf")
        or not 0 < inputs.step_minutes
        or inputs.pcc not in buses
        or len(inputs.buses) != len(buses)
        or bool(inputs.shunt_q_mvar)
        and (
            len(inputs.shunt_q_mvar) != len(inputs.buses)
            or any(not isfinite(q) for q in inputs.shunt_q_mvar)
        )
        or not 0 <= inputs.pcc_min_mw <= inputs.pcc_max_mw
        or any(d.bus not in buses or not d.id for d in devices)
        or len({d.id for d in devices}) != len(devices)
        or any(
            len(series) != n or any(len(row) != len(buses) for row in series)
            for series in (inputs.p_load_mw, inputs.q_load_mvar)
        )
        or any(
            len(d.available_mw) != n or any(not isfinite(v) or v < 0 for v in d.available_mw)
            for d in inputs.renewables
        )
    ):
        raise ValueError("interval planning clocks, device identities or bus axes differ")
    for device in inputs.storage:
        if (
            not 0 <= device.minimum_mwh <= device.initial_mwh <= device.capacity_mwh
            or (
                device.terminal_mwh is not None
                and not device.minimum_mwh <= device.terminal_mwh <= device.capacity_mwh
            )
            or (
                device.reachable_mwh is not None
                and not device.minimum_mwh
                <= device.reachable_mwh[0]
                <= device.reachable_mwh[1]
                <= device.capacity_mwh
            )
            or not (0 < device.eta_charge <= 1 and 0 < device.eta_discharge <= 1)
            or not isfinite(device.power_mw)
            or device.power_mw < 0
        ):
            raise ValueError("invalid storage capabilities: " + device.id)
    for device in (*inputs.storage, *inputs.renewables):
        if (
            not isfinite(device.reactive_limit_mvar)
            or device.reactive_limit_mvar < 0
            or (
                device.apparent_mva is None
                and device.reactive_limit_mvar != 0
                or device.apparent_mva is not None
                and not 0 < device.apparent_mva < float("inf")
            )
        ):
            raise ValueError("invalid converter capabilities: " + device.id)
    if any(
        d.reactive_over_active is not None and not 0 <= d.reactive_over_active < float("inf")
        for d in inputs.renewables
    ):
        raise ValueError("invalid renewable Q/P ratio")
    if any(
        not 0 < d.apparent_mva < float("inf")
        or not d.min_mvar <= d.max_mvar
        or max(d.min_mvar, -d.apparent_mva) > min(d.max_mvar, d.apparent_mva)
        for d in inputs.svgs
    ):
        raise ValueError("invalid SVG capabilities")
    target = inputs.pcc_target
    if target is not None and (
        not isfinite(target.p_mw)
        or not isfinite(target.q_mvar)
        or not 0 <= target.p_band_mw < float("inf")
        or not 0 <= target.q_band_mvar < float("inf")
        or target.periods is not None
        and target.periods <= 0
    ):
        raise ValueError("PCC targets must be finite")
    if inputs.load_margin and (
        len(inputs.load_margin) != n
        or any(
            not isfinite(bound.p_mw)
            or not isfinite(bound.q_mvar)
            or not 0 <= 2 * bound.p_mw <= inputs.pcc_max_mw - inputs.pcc_min_mw
            or bound.q_mvar < 0
            for bound in inputs.load_margin
        )
    ):
        raise ValueError("interval load margins must fit the declared PCC axis and capacity")


def _converter_q(
    model: Model,
    p: Scalar,
    s_mva: float | None,
    limit: float,
    ratio: float | None = None,
    start: IntervalConicStart | None = None,
    *,
    injection_only: bool = False,
) -> Variable | float:
    if s_mva is None:
        return 0.0
    cap = min(s_mva, limit)
    q = model.addVar(lb=0.0 if injection_only else -cap, ub=cap) if cap else 0.0
    apparent_limit(model, p, q, s_mva, start)
    if ratio is not None:
        model.addCons(q <= ratio * p)
        model.addCons(-q <= ratio * p)
    return q


def _model(name: str, seconds: float) -> Model:
    model = Model(name)
    model.hideOutput()
    model.setIntParam("parallel/maxnthreads", 1)
    model.setRealParam("limits/time", seconds)
    model.setRealParam("limits/gap", 1e-5)
    model.setRealParam("numerics/feastol", SCIP_FEASIBILITY_TOLERANCE)
    return model


def _add_region(
    model: Model,
    inputs: IntervalDispatchInput,
    joint_pq: PQPlanningInput | None = None,
    start: IntervalConicStart | None = None,
    *,
    track_voltage_deviation: bool = False,
    track_active_losses: bool = False,
) -> _IntervalVariables:
    objective: list[Scalar] = []
    loss_energy: list[Expr] = []
    voltage_deviations: list[Expr] = []
    periods = range(len(inputs.purchase_price))
    renewable: dict[str, list[Variable]] = {device.id: [] for device in inputs.renewables}
    reactive: dict[str, list[Variable | float]] = {
        device.id: [] for device in (*inputs.renewables, *inputs.storage, *inputs.svgs)
    }
    charge: dict[str, list[Variable]] = {device.id: [] for device in inputs.storage}
    discharge: dict[str, list[Variable]] = {device.id: [] for device in inputs.storage}
    charge_modes: dict[str, list[Variable]] = defaultdict(list)
    energy: dict[str, list[Variable]] = {device.id: [] for device in inputs.storage}
    pcc_p: list[Variable] = []
    pcc_q: list[Variable] = []
    pcc_p_floor: list[Expr] = []
    pcc_q_floor: list[Expr] = []
    meter_purchase = (
        inputs.minimize_purchased_energy or inputs.purchase_energy_limit_mwh is not None
    )
    purchased: list[Scalar] = []
    tan_phi = tan(acos(inputs.min_power_factor))
    for period in periods:
        hours = inputs.clock.duration(period) / 60
        margin = inputs.load_margin[period] if inputs.load_margin else IntervalLoadMargin(0.0, 0.0)
        reserve = (
            inputs.network_reserve[period] if inputs.network_reserve else IntervalNetworkReserve()
        )
        network_p, network_q, active_losses, reactive_losses, voltage = bind_network(
            model,
            inputs,
            reserve,
            start,
            measure_losses=track_active_losses,
        )
        if track_active_losses:
            loss_energy.append(hours * quicksum(active_losses))
        if track_voltage_deviation:
            for bus, squared_voltage in voltage.items():
                if bus != inputs.pcc:
                    deviation = model.addVar()
                    model.addCons(deviation >= squared_voltage - 1)
                    model.addCons(deviation >= 1 - squared_voltage)
                    voltage_deviations.append(hours * deviation)
        p_injection: defaultdict[str, list[Scalar]] = defaultdict(list)
        q_injection: defaultdict[str, list[Scalar]] = defaultdict(list)
        for device in inputs.renewables:
            output = model.addVar(ub=device.available_mw[period])
            renewable[device.id].append(output)
            p_injection[device.bus].append(output)
            reactive_output = _converter_q(
                model,
                output,
                device.apparent_mva,
                device.reactive_limit_mvar,
                device.reactive_over_active,
                start,
                injection_only=device.reactive_injection_only,
            )
            reactive[device.id].append(reactive_output)
            q_injection[device.bus].append(reactive_output)
        for device in inputs.storage:
            mode = model.addVar(vtype="B")
            charging = model.addVar(ub=device.power_mw)
            discharging = model.addVar(ub=device.power_mw)
            if start is not None:
                if joint_pq is None:
                    start.storage_mode(
                        device.id,
                        inputs.clock.boundary(period + 1),
                        period,
                        previous_charge=None,
                        mode=mode,
                        charge_mode=True,
                        positive=discharging,
                        negative=charging,
                    )
                else:
                    charge_modes[device.id].append(mode)
            model.addCons(charging <= device.power_mw * mode)
            model.addCons(discharging <= device.power_mw * (1 - mode))
            previous = energy[device.id][-1] if period else device.initial_mwh
            state = model.addVar(lb=device.minimum_mwh, ub=device.capacity_mwh)
            if joint_pq is None:
                model.addCons(
                    state
                    == previous
                    + hours * (device.eta_charge * charging - discharging / device.eta_discharge)
                )
            charge[device.id].append(charging)
            discharge[device.id].append(discharging)
            energy[device.id].append(state)
            net_power = discharging - charging
            p_injection[device.bus].append(net_power)
            reactive_output = _converter_q(
                model, net_power, device.apparent_mva, device.reactive_limit_mvar, start=start
            )
            reactive[device.id].append(reactive_output)
            q_injection[device.bus].append(reactive_output)
            if joint_pq is None:
                objective.append(inputs.storage_throughput_price * hours * (charging + discharging))

        for device in inputs.svgs:
            reactive_output = model.addVar(
                lb=max(device.min_mvar, -device.apparent_mva),
                ub=min(device.max_mvar, device.apparent_mva),
            )
            reactive[device.id].append(reactive_output)
            q_injection[device.bus].append(reactive_output)

        grid_p = model.addVar(
            lb=inputs.pcc_min_mw + margin.p_mw, ub=inputs.pcc_max_mw - margin.p_mw
        )
        grid_q = model.addVar(lb=-model.infinity())
        if reserve.import_low_mw:
            model.addCons(grid_p >= inputs.pcc_min_mw + margin.p_mw + reserve.import_low_mw)
        if reserve.import_high_mw:
            model.addCons(grid_p <= inputs.pcc_max_mw - margin.p_mw - reserve.import_high_mw)
        if inputs.pcc_target is not None and inputs.pcc_target.applies(period):
            target = inputs.pcc_target
            model.addCons(target.p_mw - target.p_band_mw <= grid_p)
            model.addCons(grid_p <= target.p_mw + target.p_band_mw)
            model.addCons(target.q_mvar - target.q_band_mvar <= grid_q)
            model.addCons(grid_q <= target.q_mvar + target.q_band_mvar)
        # The branch-flow relaxation can overestimate loss. Avoid relying on
        # that extra active demand or reactive compensation to meet PCC PF.
        p_floor = grid_p - quicksum(active_losses if inputs.load_margin else ()) - margin.p_mw
        q_floor = grid_q - quicksum(reactive_losses) - margin.q_mvar
        if inputs.enforce_power_factor:
            headroom = inputs.pf_headroom_mvar[period] if inputs.pf_headroom_mvar else 0.0
            q_limit = tan_phi * p_floor - headroom
            model.addCons(grid_q + margin.q_mvar + reserve.pf_positive_mvar <= q_limit)
            model.addCons(-grid_q + margin.q_mvar + reserve.pf_negative_mvar <= q_limit)
            if reactive_losses:
                model.addCons(-q_floor + reserve.pf_negative_mvar <= q_limit)
        pcc_p.append(grid_p)
        pcc_q.append(grid_q)
        pcc_p_floor.append(p_floor)
        pcc_q_floor.append(q_floor)
        network_p[inputs.pcc].append(grid_p)
        network_q[inputs.pcc].append(grid_q)
        bind_load_balance(
            model,
            inputs.buses,
            network_p,
            network_q,
            p_injection,
            q_injection,
            inputs.p_load_mw[period],
            inputs.q_load_mvar[period],
        )
        for scenario in reserve.load_scenarios:
            network_p, network_q, _, _, _ = bind_network(model, inputs, reserve, start)
            scenario_p = model.addVar(lb=inputs.pcc_min_mw, ub=inputs.pcc_max_mw)
            scenario_q = model.addVar(lb=-model.infinity())
            if inputs.enforce_power_factor:
                model.addCons(scenario_q <= tan_phi * scenario_p)
                model.addCons(-scenario_q <= tan_phi * scenario_p)
            network_p[inputs.pcc].append(scenario_p)
            network_q[inputs.pcc].append(scenario_q)
            bind_load_balance(
                model,
                inputs.buses,
                network_p,
                network_q,
                p_injection,
                q_injection,
                scenario.p_mw,
                scenario.q_mvar,
            )
        objective.append(hours * inputs.purchase_price[period] * grid_p)
        if meter_purchase:
            purchased.append(hours * grid_p)
    for device in inputs.storage:
        bounds = device.terminal_bounds(inputs.terminal_energy_tolerance_mwh)
        if bounds is not None:
            low, high = bounds
            if low == high:
                model.addCons(energy[device.id][-1] == low)
            else:
                model.addCons(energy[device.id][-1] >= low)
                model.addCons(energy[device.id][-1] <= high)
    columns = {device.id: device for device in inputs.storage}
    for checkpoint in inputs.storage_checkpoints:
        device = columns.get(checkpoint.storage_id)
        period, offset = inputs.clock.locate(checkpoint.minute)
        if (
            device is None
            or not 0 < checkpoint.minute <= inputs.clock.boundary(len(periods))
            or not device.minimum_mwh
            <= checkpoint.low_mwh
            <= checkpoint.high_mwh
            <= device.capacity_mwh
            or offset
            and (joint_pq is None or offset > joint_pq.transition(period))
        ):
            raise ValueError("storage checkpoint does not match the planning model")
        if not offset:
            at = energy[checkpoint.storage_id][period - 1]
            model.addCons(at >= checkpoint.low_mwh)
            model.addCons(at <= checkpoint.high_mwh)
    plan = None
    if joint_pq is not None:
        initial_energy = {d.id: d.initial_mwh for d in inputs.storage}
        model_stores = {
            d.resource_id: (d.energy_mwh.low, d.energy_mwh.high, d.eta_charge, d.eta_discharge)
            for d in joint_pq.storages
        }
        if (
            joint_pq.initial_energy_mwh != initial_energy
            or joint_pq.clock != inputs.clock
            or model_stores
            != {
                d.id: (d.minimum_mwh, d.capacity_mwh, d.eta_charge, d.eta_discharge)
                for d in inputs.storage
            }
        ):
            raise ValueError("interval dispatch starts from a different PCS state or clock")
        plan = bind_joint_pq(
            model,
            joint_pq,
            {
                **renewable,
                **{
                    key: [d - c for c, d in zip(charge[key], discharge[key], strict=True)]
                    for key in initial_energy
                },
                **{device.id: [0.0] * len(periods) for device in inputs.svgs},
            },
            reactive,
            {
                key: StorageEndpoints(
                    [initial, *energy[key]], charge[key], discharge[key], charge_modes[key]
                )
                for key, initial in initial_energy.items()
            },
            name="joint_pq",
            start=start,
            storage_checkpoints=tuple(
                c for c in inputs.storage_checkpoints if inputs.clock.locate(c.minute)[1]
            ),
        )
        # The endpoint grid balance includes losses. Correct its device injections
        # for the linear minute transitions when integrating purchased energy.
        for t, price in enumerate(inputs.purchase_price):
            h = joint_pq.transition(t)
            reserve = (
                inputs.network_reserve[t] if inputs.network_reserve else IntervalNetworkReserve()
            )
            for k in range(h):
                if k == 0 and t == 0:
                    continue  # The observed checkpoint is independently assessed before execution.
                import_p = pcc_p[t] + plan.injection_change_to_endpoint(t, k, "p")
                import_q = pcc_q[t] + plan.injection_change_to_endpoint(t, k, "q")
                model.addCons(import_p >= inputs.pcc_min_mw + reserve.import_low_mw)
                model.addCons(import_p <= inputs.pcc_max_mw - reserve.import_high_mw)
                if inputs.enforce_power_factor:
                    model.addCons(import_q + reserve.pf_positive_mvar <= tan_phi * import_p)
                    model.addCons(-import_q + reserve.pf_negative_mvar <= tan_phi * import_p)
            for i in range(len(joint_pq.devices.resources)):
                endpoint = plan.nodes[i, t, h, "p"]
                previous = (
                    joint_pq.initial.p_mw[i]
                    if t == 0
                    else plan.nodes[i, t - 1, joint_pq.transition(t - 1), "p"]
                )
                for k in range(1, h + 1):
                    current = plan.nodes[i, t, k, "p"]
                    correction = endpoint - (previous + current) / 2
                    objective.append(price / 60 * correction)
                    if meter_purchase:
                        purchased.append(correction / 60)
                    previous = current
        for flow in plan.throughput.values():
            objective.append(
                inputs.storage_throughput_price * quicksum((*flow.charge_mwh, *flow.discharge_mwh))
            )
    return _IntervalVariables(
        quicksum(objective),
        pcc_p,
        pcc_q,
        pcc_p_floor,
        pcc_q_floor,
        renewable,
        charge,
        discharge,
        energy,
        reactive,
        plan,
        quicksum(loss_energy),
        quicksum(voltage_deviations),
        quicksum(purchased) if meter_purchase else None,
    )


def _solve(model: Model, trace: IntervalTrace) -> tuple[Solution, str, float]:
    trace.handoff("misocp", "scip", "optimization_model")
    with trace.span("scip"):
        model.optimizeNogil()
    status = str(model.getStatus())
    trace.handoff("scip", "misocp", "solver_status")
    if model.getNSols() == 0:
        raise IntervalNoSolution(status)
    return model.getBestSol(), status, float(model.getGap())


def _result(
    model: Model,
    solution: Solution,
    variables: _IntervalVariables,
    status: str,
    relative_gap: float,
) -> IntervalDispatchSolution:
    def values(row: list[Variable] | list[Variable | float]) -> tuple[float, ...]:
        return tuple(
            float(variable)
            if isinstance(variable, (float, int))
            else float(model.getSolVal(solution, variable))
            for variable in row
        )

    return IntervalDispatchSolution(
        status=status,
        objective_cny=float(model.getSolVal(solution, variables.cost)),
        relative_gap=relative_gap,
        pcc_p_mw=values(variables.pcc_p),
        pcc_q_mvar=values(variables.pcc_q),
        wind_pv_mw={key: values(row) for key, row in variables.renewable.items()},
        storage_charge_mw={key: values(row) for key, row in variables.charge.items()},
        storage_discharge_mw={key: values(row) for key, row in variables.discharge.items()},
        storage_energy_mwh={key: values(row) for key, row in variables.energy.items()},
        resource_q_mvar={key: values(row) for key, row in variables.reactive.items()},
        pq_witness=(
            variables.joint_pq.witness(model, solution) if variables.joint_pq is not None else None
        ),
    )


def solve_intervals(
    inputs: IntervalDispatchInput,
    *,
    joint_pq: PQPlanningInput | None = None,
    trace: IntervalTrace = IntervalTrace(),
    incumbent: IntervalIncumbent | None = None,
    storage_modes: StorageModes | None = None,
    feasibility_start: bool = False,
) -> IntervalDispatchSolution:
    deadline = monotonic() + inputs.solver_seconds
    _validate(inputs)
    model = _model("interval-dispatch", inputs.solver_seconds)
    try:
        with trace.span("misocp"):
            if joint_pq is not None:
                # Minute/device replicas form a large symmetry-detection graph.
                model.setIntParam("misc/usesymmetry", 0)
            charge_periods = (
                tuple(
                    sum(device.available_mw[t] for device in inputs.renewables) > sum(load)
                    for t, load in enumerate(inputs.p_load_mw)
                )
                if inputs.minimize_purchased_energy
                else None
            )
            start = (
                IntervalConicStart(
                    inputs.purchase_price,
                    storage_modes or {},
                    charge_periods=charge_periods,
                    feasibility_only=feasibility_start,
                )
                if storage_modes is not None or feasibility_start
                else None
            )
            variables = _add_region(model, inputs, joint_pq, start)
            if inputs.purchase_energy_limit_mwh is not None:
                assert variables.purchased_mwh is not None
                model.addCons(variables.purchased_mwh <= inputs.purchase_energy_limit_mwh)
            if inputs.minimize_purchased_energy:
                assert variables.purchased_mwh is not None
                model.setObjective(variables.purchased_mwh, "minimize")
            else:
                model.setObjective(variables.cost, "minimize")
            if incumbent is not None:
                incumbent.submit(model)
            if start is not None and not model.getNSols():
                began = monotonic()
                start_deadline = began + inputs.solver_seconds * CONIC_START.budget_fraction
                if variables.purchased_mwh is not None:
                    start_deadline = min(start_deadline, deadline)
                start.submit(model, start_deadline)
                model.setRealParam(
                    "limits/time", max(0.0, inputs.solver_seconds - (monotonic() - began))
                )
            powers = start.powers if start is not None else {}
            del start  # Only the storage columns are needed after submission.
        if variables.purchased_mwh is not None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise IntervalNoSolution("timelimit")
            model.setRealParam("limits/time", remaining)
        solution, status, gap = _solve(model, trace)
        if storage_modes is not None:
            modes = solved_storage_modes(model, solution, powers)
            storage_modes.clear()
            storage_modes.update(modes)
        if (
            incumbent is not None
            and inputs.purchase_energy_limit_mwh is None
            and (status == "timelimit" or inputs.minimize_purchased_energy)
        ):
            incumbent.capture(model, solution)
        result = _result(model, solution, variables, status, gap)
        bound = float(model.getDualbound())
        if variables.purchased_mwh is not None:
            result = replace(
                result,
                objective_mwh=max(0.0, float(model.getSolVal(solution, variables.purchased_mwh))),
            )
        if inputs.minimize_purchased_energy:
            return replace(
                result, objective_lower_bound_mwh=bound if abs(bound) < model.infinity() else None
            )
        return replace(
            result, objective_lower_bound_cny=bound if abs(bound) < model.infinity() else None
        )
    finally:
        model.free()


def _validate_cluster_intervals(inputs: ClusterIntervalDispatchInput) -> int:
    names = tuple(name for name, _ in inputs.regions)
    axes = {(region.clock, len(region.purchase_price)) for _, region in inputs.regions}
    if (
        len(names) < 2
        or len(set(names)) != len(names)
        or any(not name for name in names)
        or len(axes) != 1
        or not isfinite(inputs.pcc_max_mw)
        or not 0 <= inputs.pcc_max_mw
        or not 0 < inputs.min_power_factor <= 1
        or not isfinite(inputs.solver_seconds)
        or not 0 < inputs.solver_seconds
    ):
        raise ValueError("invalid joint interval clock, region identities or PCC limits")
    for _, region in inputs.regions:
        _validate(region)

    _, periods = axes.pop()
    _validate_pf_headroom(inputs.pf_headroom_mvar, periods)
    _validate_reserve(inputs.network_reserve, periods, 0, 0)
    return periods


def solve_cluster_intervals(
    inputs: ClusterIntervalDispatchInput,
    *,
    trace: IntervalTrace = IntervalTrace(),
    joint_pq: dict[str, PQPlanningInput] | None = None,
    feasibility_start: bool = False,
) -> ClusterIntervalDispatchSolution:
    """Propose joint interval targets subject to the aggregate PCC constraints."""
    periods = _validate_cluster_intervals(inputs)
    model = _model("cluster-interval-dispatch", inputs.solver_seconds)
    try:
        with trace.span("misocp"):
            objective = inputs.objective
            track_voltage = objective.mode == "voltage" or objective.voltage_budget_pu2 is not None
            start: IntervalConicStart | None = None
            region_start: IntervalConicStart | None = None
            regions: dict[str, _IntervalVariables] = {}
            for name, region in inputs.regions:
                region_start = (
                    IntervalConicStart(region.purchase_price, {}, feasibility_only=True)
                    if feasibility_start
                    else None
                )
                regions[name] = _add_region(
                    model,
                    region,
                    (joint_pq or {}).get(name),
                    region_start,
                    track_voltage_deviation=track_voltage,
                    track_active_losses=objective.mode == "loss",
                )
                if start is None:
                    start = region_start
                elif region_start is not None:
                    start.include(region_start)
            del region_start
            _add_joint_pcc(model, inputs, regions, periods)
            cost: Expr = quicksum(region.cost for region in regions.values())
            loss = quicksum(region.loss_mwh for region in regions.values())
            voltage = quicksum(region.voltage_deviation_bus_hours for region in regions.values())
            if track_voltage:
                bus_hours = _cluster_bus_hours(inputs, periods)
                if bus_hours:
                    voltage = voltage / bus_hours
            if objective.voltage_budget_pu2 is not None:
                model.addCons(voltage <= objective.voltage_budget_pu2)
            model.setObjective(
                {"cost": cost, "voltage": voltage, "loss": loss}[objective.mode], "minimize"
            )
            if start is not None:
                began = monotonic()
                start.submit(model, began + inputs.solver_seconds * CONIC_START.budget_fraction)
                model.setRealParam(
                    "limits/time", max(0.0, inputs.solver_seconds - (monotonic() - began))
                )
                del start
        solution, status, gap = _solve(model, trace)
        return ClusterIntervalDispatchSolution(
            status=status,
            objective_cny=float(model.getSolVal(solution, cost)),
            relative_gap=gap,
            regions={
                name: _result(model, solution, region, status, gap)
                for name, region in regions.items()
            },
        )
    finally:
        model.free()


def _cluster_bus_hours(inputs: ClusterIntervalDispatchInput, periods: int) -> float:
    return sum(
        (len(region.buses) - 1) * region.clock.boundary(periods) / 60
        for _, region in inputs.regions
    )


@dataclass(frozen=True)
class _JointPccLimit:
    period: int
    p: float = 0.0
    q: float = 0.0
    p_floor: float = 0.0
    q_floor: float = 0.0
    upper: float = 0.0

    def expression(self, variables: _IntervalVariables) -> Expr:
        t = self.period
        return (
            self.p * variables.pcc_p[t]
            + self.q * variables.pcc_q[t]
            + self.p_floor * variables.pcc_p_floor[t]
            + self.q_floor * variables.pcc_q_floor[t]
        )


def _joint_pcc_limits(
    inputs: ClusterIntervalDispatchInput, periods: int
) -> tuple[_JointPccLimit, ...]:
    tan_phi = tan(acos(inputs.min_power_factor))
    limits: list[_JointPccLimit] = []
    for period in range(periods):
        reserve = (
            inputs.network_reserve[period] if inputs.network_reserve else IntervalNetworkReserve()
        )
        margins = [region.load_margin[period] for _, region in inputs.regions if region.load_margin]
        p_margin = sum(bound.p_mw for bound in margins)
        q_margin = sum(bound.q_mvar for bound in margins)
        limits.append(
            _JointPccLimit(period, p=1, upper=inputs.pcc_max_mw - p_margin - reserve.import_high_mw)
        )
        if reserve.import_low_mw:
            limits.append(_JointPccLimit(period, p=-1, upper=-reserve.import_low_mw))
        headroom = inputs.pf_headroom_mvar[period] if inputs.pf_headroom_mvar else 0.0
        limits.extend(
            (
                _JointPccLimit(
                    period,
                    q=1,
                    p_floor=-tan_phi,
                    upper=-headroom - q_margin - reserve.pf_positive_mvar,
                ),
                _JointPccLimit(
                    period,
                    q=-1,
                    p_floor=-tan_phi,
                    upper=-headroom - q_margin - reserve.pf_negative_mvar,
                ),
            )
        )
        if margins:
            limits.append(
                _JointPccLimit(
                    period,
                    p_floor=-tan_phi,
                    q_floor=-1,
                    upper=-headroom - reserve.pf_negative_mvar,
                )
            )
    return tuple(limits)


def _add_joint_pcc(
    model: Model,
    inputs: ClusterIntervalDispatchInput,
    regions: dict[str, _IntervalVariables],
    periods: int,
) -> None:
    for limit in _joint_pcc_limits(inputs, periods):
        model.addCons(
            quicksum(limit.expression(region) for region in regions.values()) <= limit.upper
        )


def solve_distributed_cluster_intervals(
    inputs: ClusterIntervalDispatchInput,
    *,
    trace: IntervalTrace = IntervalTrace(),
    joint_pq: dict[str, PQPlanningInput] | None = None,
    feasibility_start: bool = False,
) -> ClusterIntervalDispatchSolution:
    """Coordinate independent regional SCIP models using only coupling offers."""
    periods = _validate_cluster_intervals(inputs)
    deadline = monotonic() + inputs.solver_seconds
    limits = _joint_pcc_limits(inputs, periods)
    upper = tuple(limit.upper for limit in limits)
    objective = inputs.objective
    voltage_budget = objective.voltage_budget_pu2
    if voltage_budget is not None:
        upper += (voltage_budget,)
    bus_hours = _cluster_bus_hours(inputs, periods)

    def solve_region(index: int, request: OfferRequest, seconds: float) -> RegionalOffer:
        name, region = inputs.regions[index]
        local_deadline = monotonic() + seconds
        local_trace = replace(trace, region=name)
        model = _model("regional-interval-offer", seconds)
        try:
            with local_trace.span("misocp"):
                start = (
                    IntervalConicStart(region.purchase_price, {}, feasibility_only=True)
                    if feasibility_start
                    else None
                )
                variables = _add_region(
                    model,
                    region,
                    (joint_pq or {}).get(name),
                    start,
                    track_voltage_deviation=objective.mode == "voltage"
                    or voltage_budget is not None,
                    track_active_losses=objective.mode == "loss",
                )
                voltage = (
                    variables.voltage_deviation_bus_hours / bus_hours if bus_hours else quicksum(())
                )
                goal = {"cost": variables.cost, "loss": variables.loss_mwh, "voltage": voltage}[
                    objective.mode
                ]
                coupling = tuple(limit.expression(variables) for limit in limits)
                if voltage_budget is not None:
                    coupling += (voltage,)
                if request.budget is not None:
                    for value, upper_bound in zip(coupling, request.budget, strict=True):
                        model.addCons(value <= upper_bound)
                price = quicksum(
                    x * value for x, value in zip(request.prices, coupling, strict=True) if x
                )
                model.setObjective(price if request.phase_one else goal + price, "minimize")
                if start is not None:
                    start.submit(
                        model,
                        min(local_deadline, monotonic() + seconds * CONIC_START.budget_fraction),
                    )
                remaining = local_deadline - monotonic()
                if remaining <= 0:
                    raise IntervalNoSolution("timelimit")
                model.setRealParam("limits/time", remaining)
            solution, status, gap = _solve(model, local_trace)
            return RegionalOffer(
                _result(model, solution, variables, status, gap),
                tuple(float(model.getSolVal(solution, value)) for value in coupling),
                float(model.getSolVal(solution, goal)),
            )
        finally:
            model.free()

    selected = coordinate_offers(
        upper,
        len(inputs.regions),
        solve_region,
        deadline,
        tolerance=SCIP_FEASIBILITY_TOLERANCE,
    )
    status = "distributed_feasible"
    gap = float("inf")
    return ClusterIntervalDispatchSolution(
        status,
        sum(offer.dispatch.objective_cny for offer in selected),
        gap,
        {
            name: replace(offer.dispatch, status=status, relative_gap=gap)
            for (name, _), offer in zip(inputs.regions, selected, strict=True)
        },
    )
