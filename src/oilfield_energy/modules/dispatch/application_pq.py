"""Sparse nominal P/Q dynamics shared by the solver and independent assessment."""

from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction as F
from math import cos, pi, sin
from typing import Literal

from oilfield_energy.modules.resources.api import (
    linear_power_means,
    linear_storage_energy,
    linear_storage_extrema,
)
from oilfield_energy.modules.resources.contracts import StorageEnergyParameters, TubeCommand

from .contracts_pq import PQPlanningInput, PQPlanningWitness

Axis = Literal["p", "q", "up", "uq", "dq"]


@dataclass(frozen=True, slots=True)
class PQTerm:
    resource: int
    window: int
    step: int
    axis: Axis
    coefficient: float


@dataclass(frozen=True, slots=True)
class PQRow:
    terms: tuple[PQTerm, ...]
    upper: float
    equality: bool = False


def iter_pq_planning_rows(x: PQPlanningInput) -> Iterator[PQRow]:
    """Five-minute default is a construction horizon, not a tracking deadline.

    Every state and command uses its own minute boundary. Matched P/Q responses
    traverse convex segments; unmatched responses use conservative rectangles.
    All channels follow linear paths between minute nodes; the final node is
    held for the remainder of each economic interval.
    """
    if x.version == "single-pq-planning-v2":
        raise ValueError("historical P/Q witnesses require the archived model")

    def row(terms: list[PQTerm], upper: float, equality: bool = False) -> PQRow:
        # Substitute the real initial state or the preceding window's endpoint.
        resolved: list[PQTerm] = []
        for term in terms:
            if term.step == 0 and term.axis in ("p", "q"):
                if term.window == 0:
                    values = x.initial.p_mw if term.axis == "p" else x.initial.q_mvar
                    upper -= term.coefficient * values[term.resource]
                    continue
                term = PQTerm(
                    term.resource, term.window - 1, x.transition(term.window - 1), term.axis, term.coefficient
                )
            resolved.append(term)
        return PQRow(tuple(resolved), upper, equality)

    for t in range(x.planning_steps):
        h, m = x.transition(t), x.clock.duration(t)
        start = x.clock.boundary(t)
        for i, r in enumerate(x.devices.resources):

            def term(k: int, axis: Axis, c: float = 1.0) -> PQTerm:
                return PQTerm(i, t, k, axis, c)

            facets = [(0.0, 1.0, r.q.high), (0.0, -1.0, -r.q.low)]
            if r.q_over_p is not None:
                facets += [(-r.q_over_p, 1.0, 0.0), (-r.q_over_p, -1.0, 0.0)]
            # The disk remains exact in the execution certificate. This inner
            # polygon is only a nominal economic construction, with its own ID.
            facets += (
                [(0.0, 1.0, r.s_mva), (0.0, -1.0, r.s_mva)]
                if r.kind == "svg"
                else [
                    (
                        cos(2 * pi * j / x.polygon_sides),
                        sin(2 * pi * j / x.polygon_sides),
                        r.s_mva * cos(pi / x.polygon_sides),
                    )
                    for j in range(x.polygon_sides)
                ]
            )
            for k in range(1, h + 1):
                dynamics: tuple[tuple[Axis, Axis, float], ...] = (
                    ("p", "up", r.alpha_p),
                    ("q", "uq", x.devices.alpha_q),
                )
                for axis, command, alpha in dynamics:
                    zero_active = r.kind in ("wind", "pv") and (
                        x.p_ceiling_mw[start + k][i] == 0
                        or (
                            k == h
                            and min(
                                x.p_ceiling_mw[start + j][i] for j in range(h, m + 1)
                            )
                            == 0
                        )
                    )
                    zero_axis = zero_active and (axis == "p" or r.q_over_p is not None)
                    if zero_axis:
                        # A declared zero ceiling fixes this branch: command and
                        # state are zero, but only if the exact device settling
                        # condition permits it. No limiter or capability is relaxed.
                        yield row([term(k, axis)], 0, True)
                        yield row([term(k, command)], 0, True)
                        for sign in (-1, 1):
                            yield row(
                                [term(k - 1, axis, sign * (1 - alpha))],
                                x.settling_utilization * x.devices.settling_resolution,
                            )
                        continue
                    yield row(
                        [
                            term(k, axis),
                            term(k - 1, axis, -(1 - alpha)),
                            term(k, command, -alpha),
                        ],
                        0,
                        True,
                    )
                boundaries: tuple[tuple[Axis, int], ...] = (
                    ("up", start + k - 1),
                    ("p", start + k),
                )
                for axis, minute in boundaries:
                    yield row([term(k, axis)], x.p_ceiling_mw[minute][i])
                    yield row([term(k, axis, -1)], -r.p.low)
                yield row(
                    [term(k, "p"), term(k - 1, "p", -1)],
                    x.ramp_utilization * r.ramp_p_mw,
                )
                yield row(
                    [term(k, "p", -1), term(k - 1, "p")],
                    x.ramp_utilization * r.ramp_p_mw,
                )
                yield row([term(k, "q"), term(k - 1, "q", -1), term(k, "dq", -1)], 0)
                yield row([term(k, "q", -1), term(k - 1, "q"), term(k, "dq", -1)], 0)
                for a, b, limit in facets:
                    yield row([term(k, "up", a), term(k, "uq", b)], limit)
                    yield row([term(k, "p", a), term(k, "q", b)], limit)
            # The endpoint is held over the remainder; all future minute caps,
            # including the next interval boundary, must therefore allow it.
            yield row(
                [term(h, "p")],
                min(x.p_ceiling_mw[start + k][i] for k in range(h, m + 1)),
            )
            for a, b, limit in facets:
                yield row(
                    [term(h, "p", a), term(h, "q", b / (1 - x.reserve_fraction))], limit
                )
        for k in range(1, h + 1):
            yield row(
                [PQTerm(i, t, k, "dq", 1) for i in range(len(x.devices.resources))],
                x.ramp_utilization * x.devices.aggregate_q_ramp_mvar,
            )


def pq_planning_rows(x: PQPlanningInput) -> tuple[PQRow, ...]:
    return tuple(iter_pq_planning_rows(x))


def nominal_pq_nodes(w: PQPlanningWitness) -> tuple[tuple[TubeCommand, ...], ...]:
    """Minute boundary states for each nominal transition, including its observed start."""
    x = w.inputs
    ps, qs = x.initial.p_mw, x.initial.q_mvar
    periods: list[tuple[TubeCommand, ...]] = []
    for t, commands in enumerate(w.commands):
        nodes = [TubeCommand(p_mw=ps, q_mvar=qs)]
        for k, command in enumerate(commands, 1):
            def response(
                i: int, source: float, u: float, alpha: float, reactive: bool
            ) -> float:
                r = x.devices.resources[i]
                z = (1 - F(alpha)) * F(source) + F(alpha) * F(u)
                zero = r.kind in ("wind", "pv") and (
                    x.p_ceiling_mw[x.clock.boundary(t) + k][i] == 0
                    or (
                        k == x.transition(t)
                        and min(
                            x.p_ceiling_mw[x.clock.boundary(t) + j][i]
                            for j in range(x.transition(t), x.clock.duration(t) + 1)
                        )
                        == 0
                    )
                )
                if (
                    zero
                    and (not reactive or r.q_over_p is not None)
                    and u == 0
                    and abs(z) <= F(x.devices.settling_resolution)
                ):
                    return 0.0
                return float(z)

            next_p = tuple(
                response(i, p, u, r.alpha_p, False)
                for i, (r, p, u) in enumerate(
                    zip(x.devices.resources, ps, command.p_mw, strict=True)
                )
            )
            next_q = tuple(
                response(i, q, u, x.devices.alpha_q, True)
                for i, (q, u) in enumerate(zip(qs, command.q_mvar, strict=True))
            )
            nodes.append(TubeCommand(p_mw=next_p, q_mvar=next_q))
            ps, qs = next_p, next_q
        periods.append(tuple(nodes))
        ps, qs = w.endpoints[t].p_mw, w.endpoints[t].q_mvar
    return tuple(periods)


def pq_witness_violation(w: PQPlanningWitness) -> float:
    """Reconstruct nominal states, then evaluate all rows independently of SCIP.

    This is nominal dynamics evidence, never a robust AC or tracking certificate.
    """
    x = w.inputs
    values: dict[tuple[int, int, int, Axis], float] = {}
    endpoint_residual = 0.0
    states = nominal_pq_nodes(w)
    ps, qs = x.initial.p_mw, x.initial.q_mvar
    for t, commands in enumerate(w.commands):
        for k, command in enumerate(commands, 1):

            node = states[t][k]
            next_p, next_q = node.p_mw, node.q_mvar
            for i in range(len(ps)):
                axes: tuple[tuple[Axis, float], ...] = (
                    ("p", next_p[i]),
                    ("q", next_q[i]),
                    ("up", command.p_mw[i]),
                    ("uq", command.q_mvar[i]),
                    ("dq", abs(next_q[i] - qs[i])),
                )
                for axis, value in axes:
                    values[i, t, k, axis] = value
            ps, qs = next_p, next_q
        endpoint = w.endpoints[t]
        endpoint_residual = max(
            (
                endpoint_residual,
                *(abs(a - b) for a, b in zip(ps, endpoint.p_mw, strict=True)),
                *(abs(a - b) for a, b in zip(qs, endpoint.q_mvar, strict=True)),
            )
        )
        for i in range(len(ps)):
            # Endpoint equality is independently checked against the recurrence.
            values[i, t, x.transition(t), "p"] = endpoint.p_mw[i]
            values[i, t, x.transition(t), "q"] = endpoint.q_mvar[i]
        ps, qs = endpoint.p_mw, endpoint.q_mvar
    violation = endpoint_residual
    for row in iter_pq_planning_rows(x):
        delta = sum(
            term.coefficient * values[term.resource, term.window, term.step, term.axis]
            for term in row.terms
        ) - row.upper
        violation = max(violation, abs(delta) if row.equality else delta)
    return violation



@dataclass(frozen=True)
class NominalStorageReplay:
    energy_mwh: tuple[float, ...]
    throughput_mwh: float
    minute_energy_mwh: tuple[float, ...]


def replay_pq_storage(
    witness: PQPlanningWitness, *, tolerance_mwh: float
) -> dict[str, NominalStorageReplay]:
    """Replay every PCS over each minute segment and the subsequent hold."""
    x = witness.inputs
    indices = {r.resource_id: i for i, r in enumerate(x.devices.resources)}
    result: dict[str, NominalStorageReplay] = {}
    for store in x.storages:
        key = store.resource_id
        i = indices[key]
        params = StorageEnergyParameters(
            x.devices.step_minutes, store.eta_charge, store.eta_discharge
        )
        energy = F(x.initial_energy_mwh[key])
        previous = F(x.initial.p_mw[i])
        alpha = F(x.devices.resources[i].alpha_p)
        trajectory = [float(energy)]
        minute_energy = [float(energy)]
        throughput = F(0)

        def advance(a: F, b: F, parameters: StorageEnergyParameters) -> None:
            nonlocal energy, throughput
            lo, hi = linear_storage_extrema(a, b, parameters)
            if energy + lo < F(store.energy_mwh.low) - F(
                tolerance_mwh
            ) or energy + hi > F(store.energy_mwh.high) + F(tolerance_mwh):
                raise ValueError("joint P/Q PCS energy leaves its bounds: " + key)
            energy += linear_storage_energy(a, b, parameters)
            throughput += (
                sum(linear_power_means(a, b)) * F(parameters.step_minutes) / 60
            )

        for t, (commands, endpoint) in enumerate(zip(witness.commands, witness.endpoints, strict=True)):
            for command in commands:
                current = (1 - alpha) * previous + alpha * F(command.p_mw[i])
                advance(previous, current, params)
                minute_energy.append(float(energy))
                previous = current
            previous = F(endpoint.p_mw[i])
            hold = x.clock.duration(t) - len(commands)
            if hold:
                start = energy
                delta = linear_storage_energy(previous, previous, params)
                advance(
                    previous,
                    previous,
                    StorageEnergyParameters(
                        hold, params.eta_charge, params.eta_discharge
                    ),
                )
                minute_energy.extend(float(start + k * delta) for k in range(1, hold + 1))
            trajectory.append(float(energy))
        result[key] = NominalStorageReplay(tuple(trajectory), float(throughput), tuple(minute_energy))
    return result
