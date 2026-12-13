"""SCIP bindings for nominal minute P/Q transitions and independent PCS energy."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction as F
from math import inf, nextafter, sqrt
from typing import cast

from pyscipopt import Expr, Model, Variable
from pyscipopt.scip import Solution

from oilfield_energy.modules.resources.contracts import TubeCommand

from ..application_pq import Axis, PQRow, iter_pq_planning_rows
from ..contracts_hourly import StorageEnergyCheckpoint
from ..contracts_pq import PQPlanningInput, PQPlanningWitness
from .interval_conic_start import IntervalConicStart
from .misocp_execution import sum_scalar_expressions as quicksum

Scalar = Expr | float
NodeKey = tuple[int, int, int, Axis]


def _bind_row(model: Model, nodes: Mapping[NodeKey, Scalar], row: PQRow, name: str) -> None:
    """Bind single-variable limits directly. Keep contradictions for SCIP to report."""
    terms: list[tuple[float, Scalar]] = []
    for term in row.terms:
        value = nodes[term.resource, term.window, term.step, term.axis]
        if term.coefficient and not (isinstance(value, (int, float)) and value == 0):
            terms.append((term.coefficient, value))
    if not terms and (row.upper == 0 or not row.equality and row.upper >= 0):
        return
    if len(terms) == 1:
        coefficient, variable = terms[0]
        if isinstance(variable, Variable):
            low, high = variable.getLbOriginal(), variable.getUbOriginal()
            if abs(coefficient) == 1:
                bound = coefficient * row.upper
                lower = row.equality or coefficient < 0
                upper = row.equality or coefficient > 0
                if not ((lower and bound > high) or (upper and bound < low)):
                    if lower and bound > low:
                        model.chgVarLb(variable, bound)
                    if upper and bound < high:
                        model.chgVarUb(variable, bound)
                    return
            elif not row.equality:
                # Round outward before declaring the entire interval feasible.
                extreme = high if coefficient > 0 else low
                if (
                    not model.isInfinity(abs(extreme))
                    and nextafter(coefficient * extreme, inf) <= row.upper
                ):
                    return
    expression = quicksum(coefficient * value for coefficient, value in terms)
    model.addCons(expression == row.upper if row.equality else expression <= row.upper, name=name)


@dataclass(frozen=True)
class StorageEndpoints:
    """Existing interval variables, in chronological order, all in MW/MWh."""

    energy: Sequence[Scalar]  # Includes the starting boundary.
    charge: Sequence[Scalar]
    discharge: Sequence[Scalar]
    charge_modes: Sequence[Variable] = ()


@dataclass(frozen=True)
class StorageThroughput:
    charge_mwh: tuple[Expr, ...]
    discharge_mwh: tuple[Expr, ...]


@dataclass(frozen=True)
class JointPQVariables:
    inputs: PQPlanningInput
    nodes: dict[tuple[int, int, int, Axis], Scalar]
    throughput: dict[str, StorageThroughput]

    def injection_change_to_endpoint(self, period: int, minute: int, axis: Axis):
        last = self.inputs.transition(period)
        return quicksum(
            self.nodes[i, period, last, axis]
            - (
                self.nodes[i, period, minute, axis]
                if minute
                else self.nodes[i, period - 1, self.inputs.transition(period - 1), axis]
            )
            for i in range(len(self.inputs.devices.resources))
        )

    def witness(self, model: Model, solution: Solution) -> PQPlanningWitness:
        x = self.inputs

        def number(value: Scalar) -> float:
            return (
                float(value)
                if isinstance(value, (float, int))
                else float(model.getSolVal(solution, value))
            )

        def command(t: int, k: int, p_axis: Axis, q_axis: Axis) -> TubeCommand:
            ps: list[float] = []
            qs: list[float] = []
            for i, device in enumerate(x.devices.resources):
                p = number(self.nodes[i, t, k, p_axis])
                q = number(self.nodes[i, t, k, q_axis])
                boundary = x.clock.boundary(t) + k
                ceiling = x.p_ceiling_mw[boundary - (p_axis == "up")][i]
                if p_axis == "p" and k == x.transition(t):
                    ceiling = min(
                        row[i] for row in x.p_ceiling_mw[boundary : x.clock.boundary(t + 1) + 1]
                    )
                active = min(ceiling, max(device.p.low, p))
                cap = sqrt(max(0.0, device.s_mva**2 - active**2))
                ratio_cap = (
                    F(device.q_over_p) * max(F(0), F(active))
                    if device.q_over_p is not None
                    else None
                )
                if ratio_cap is not None:
                    cap = min(cap, float(ratio_cap))
                while cap > 0 and (
                    F(cap) ** 2 + F(active) ** 2 > F(device.s_mva) ** 2
                    or (ratio_cap is not None and F(cap) > ratio_cap)
                ):
                    cap = nextafter(cap, 0.0)
                reactive = min(device.q.high, cap, max(device.q.low, -cap, q))
                if max(abs(p - active), abs(q - reactive)) > 1e-6:
                    raise RuntimeError("nominal command exceeds physical normalization tolerance")
                ps.append(active)
                qs.append(reactive)
            return TubeCommand(p_mw=tuple(ps), q_mvar=tuple(qs))

        return PQPlanningWitness(
            inputs=x,
            commands=tuple(
                tuple(command(t, k, "up", "uq") for k in range(1, x.transition(t) + 1))
                for t in range(x.planning_steps)
            ),
            endpoints=tuple(command(t, x.transition(t), "p", "q") for t in range(x.planning_steps)),
        )


def linear_power_areas(
    model: Model,
    ap: Scalar,
    an: Scalar,
    bp: Scalar,
    bn: Scalar,
    pmax: float,
    name: str,
    start: IntervalConicStart | None = None,
) -> tuple[Variable, Expr]:
    """Encode the signed linear-segment means, including a zero crossing.

    Endpoint sign decompositions are mutually exclusive. At rest, the
    upper bound fixes A+ to zero without division by zero.
    """
    area = model.addVar(name=name, lb=0, ub=pmax)
    model.addCons(area <= (ap + bp) / 2)
    row = model.addCons(2 * area * (ap + an + bp + bn) == (ap + bp) ** 2)
    if start is not None:
        start.equalities[row.ptr()] = area - (ap + bp) / 2
    negative = area - (ap - an + bp - bn) / 2
    model.addCons(negative >= 0)
    return area, negative


def _storage_path(
    model: Model,
    x: PQPlanningInput,
    nodes: Mapping[tuple[int, int, int, Axis], Scalar],
    stores: Mapping[str, StorageEndpoints],
    name: str,
    storage_checkpoints: tuple[StorageEnergyCheckpoint, ...],
    start: IntervalConicStart | None,
) -> dict[str, StorageThroughput]:
    indices = {r.resource_id: i for i, r in enumerate(x.devices.resources)}
    result: dict[str, StorageThroughput] = {}
    bounds = {(c.storage_id, c.minute): c for c in storage_checkpoints}
    for store in x.storages:
        key = store.resource_id
        i = indices[key]
        endpoint = stores[key]
        device = x.devices.resources[i]
        pmax = max(-device.p.low, device.p.high)
        initial = x.initial.p_mw[i]
        previous_charge = initial < 0 if initial else None
        previous = max(0.0, initial), max(0.0, -initial)
        lo, hi = store.energy_mwh.low, store.energy_mwh.high
        ec, ed = store.eta_charge, store.eta_discharge
        charge_mwh: list[Expr] = []
        discharge_mwh: list[Expr] = []
        for t in range(x.planning_steps):
            hold = (x.clock.duration(t) - x.transition(t)) / 60
            charge: list[Scalar] = []
            discharge: list[Scalar] = []
            energy = quicksum([endpoint.energy[t]])
            for k in range(1, x.transition(t) + 1):
                label = f"{name}.{key}[{t},{k}]"
                endpoint_step = k == x.transition(t)
                if endpoint_step:
                    positive, negative = endpoint.discharge[t], endpoint.charge[t]
                    mode = endpoint.charge_modes[t] if endpoint.charge_modes else None
                elif pmax == 0:
                    positive, negative = 0.0, 0.0
                    mode = None
                else:
                    positive = model.addVar(name=label + ".discharge", ub=device.p.high)
                    negative = model.addVar(name=label + ".charge", ub=-device.p.low)
                    mode = model.addVar(name=label + ".sign", vtype="B")
                    model.addCons(nodes[i, t, k, "p"] == positive - negative)
                    model.addCons(positive <= device.p.high * mode)
                    model.addCons(negative <= -device.p.low * (1 - mode))
                if (
                    start is not None
                    and mode is not None
                    and isinstance(positive, Variable)
                    and isinstance(negative, Variable)
                ):
                    previous_charge = start.storage_mode(
                        key,
                        x.start_step + x.clock.boundary(t) + k,
                        t,
                        previous_charge=previous_charge,
                        mode=mode,
                        charge_mode=endpoint_step,
                        positive=positive,
                        negative=negative,
                    )
                ap, an = previous
                if pmax == 0:
                    area, negative_area = 0.0, 0.0
                elif isinstance(ap, float) and isinstance(an, float) and ap == an == 0.0:
                    area, negative_area = positive / 2, negative / 2
                else:
                    area, negative_area = linear_power_areas(
                        model, ap, an, positive, negative, pmax, label + ".area", start
                    )
                # Conservative interior limits, including sign reversals.
                model.addCons(energy - (ap + positive) / (60 * ed) >= lo)
                model.addCons(energy + (an + negative) * ec / 60 <= hi)
                energy = energy + (ec * negative_area - area / ed) / 60
                model.addCons(energy >= lo)
                model.addCons(energy <= hi)
                checkpoint = bounds.get((key, x.clock.boundary(t) + k))
                if checkpoint is not None:
                    model.addCons(energy >= checkpoint.low_mwh)
                    model.addCons(energy <= checkpoint.high_mwh)
                charge.append(negative_area / 60)
                discharge.append(area / 60)
                previous = positive, negative
            charge_mwh.append(quicksum(charge) + hold * endpoint.charge[t])
            discharge_mwh.append(quicksum(discharge) + hold * endpoint.discharge[t])
            model.addCons(
                endpoint.energy[t + 1]
                == energy + hold * (ec * endpoint.charge[t] - endpoint.discharge[t] / ed),
                name=f"{name}.{key}.energy[{t}]",
            )
        result[key] = StorageThroughput(tuple(charge_mwh), tuple(discharge_mwh))
    return result


def bind_joint_pq(
    model: Model,
    inputs: PQPlanningInput,
    active: Mapping[str, Sequence[Scalar]],
    reactive: Mapping[str, Sequence[Scalar]],
    storage: Mapping[str, StorageEndpoints],
    *,
    name: str,
    storage_checkpoints: tuple[StorageEnergyCheckpoint, ...] = (),
    start: IntervalConicStart | None = None,
) -> JointPQVariables:
    """Attach the same P/Q and energy equations to either network assembly."""
    steps = inputs.planning_steps
    ids = {r.resource_id for r in inputs.devices.resources}
    if (
        ids != set(active)
        or ids != set(reactive)
        or {s.resource_id for s in inputs.storages} != set(storage)
        or any(len(v) != steps for v in (*active.values(), *reactive.values()))
        or any(
            (len(s.energy), len(s.charge), len(s.discharge)) != (steps + 1, steps, steps)
            for s in storage.values()
        )
    ):
        raise ValueError("joint P/Q model axes do not match the dispatch variables")

    nodes: dict[tuple[int, int, int, Axis], Scalar] = {}
    for t in range(steps):
        h = inputs.transition(t)
        for i, device in enumerate(inputs.devices.resources):
            key = device.resource_id
            for k in range(1, h + 1):
                for axis, limits, endpoint in (
                    ("p", device.p, active[key][t]),
                    ("q", device.q, reactive[key][t]),
                    ("up", device.p, None),
                    ("uq", device.q, None),
                    ("dq", None, None),
                ):
                    if k == h and endpoint is not None:
                        value = endpoint
                    else:
                        low = limits.low if limits is not None else 0.0
                        high = (
                            limits.high
                            if limits is not None
                            else min(
                                device.q.high - device.q.low,
                                inputs.devices.aggregate_q_ramp_mvar,
                            )
                        )
                        value = (
                            low
                            if low == high
                            else model.addVar(name=f"{name}.{key}.{axis}[{t},{k}]", lb=low, ub=high)
                        )
                    nodes[i, t, k, cast(Axis, axis)] = value
                if device.q_over_p is not None:
                    ratio = (1 - 1e-6) * device.q_over_p
                    ratio_axes: tuple[tuple[Axis, Axis], ...] = (("p", "q"), ("up", "uq"))
                    for p_axis, q_axis in ratio_axes:
                        for sign in (-1, 1):
                            model.addCons(
                                quicksum([sign * nodes[i, t, k, q_axis]])
                                <= ratio * nodes[i, t, k, p_axis]
                            )
    for j, row in enumerate(iter_pq_planning_rows(inputs)):
        _bind_row(model, nodes, row, f"{name}.row[{j}]")
    return JointPQVariables(
        inputs,
        nodes,
        _storage_path(model, inputs, nodes, storage, name, storage_checkpoints, start),
    )
