"""Causal feeder Q experiment with archived non-SVG native paths held fixed."""

import argparse
import gzip
import json
from fractions import Fraction as F
from hashlib import file_digest, sha256
from math import fsum, hypot
from pathlib import Path

import numpy as np
from scipy.optimize import minimize

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import downstream_buses, radial_point_observation
from oilfield_energy.modules.resources.api import (
    device_response,
    held_command_for_endpoint,
    sample_device_path,
)
from oilfield_energy.modules.resources.contracts import MultiDevicePathTrace, MultiDeviceState, TubeCommand
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

from experiments.optimization_goal.continuous_supply import SupplyBounds, exact_net
from experiments.optimization_goal.single_native_replay import SingleNativeMinute


def point(grid, net):
    p, q = (tuple(map(float, axis)) for axis in net)
    return radial_point_observation(grid, p, q, branch_powers=True)


def distribute(room, requested):
    """Equal sharing with saturation, conserving a signed movement request."""
    delta = {}
    left = abs(requested)
    for j, i in enumerate(sorted(room, key=room.get)):
        amount = min(room[i], left / (len(room) - j))
        delta[i] = amount if requested > 0 else -amount
        left -= amount
    return delta


def voltage_dispatch(domain, forecast, observation, roots, axes, budget, trial, *, adaptive=False, margin_pu=None):
    """Use the radial AC solution for voltage and loss sensitivity to SVG location."""
    grid, model = domain.network, domain.devices
    p, q = (tuple(map(float, axis)) for axis in exact_net(domain, observation, forecast))
    locations = [grid.buses.index(model.resources[i].bus) for i in axes]
    bounds = []
    for i in axes:
        device = model.resources[i]
        current = forecast.q_mvar[i]
        bounds.append(tuple(model.alpha_q * (x - current) for x in
                            (max(device.q.low, -device.s_mva), min(device.q.high, device.s_mva))))
    cache = {}
    band = grid.voltage_max_pu - grid.voltage_min_pu
    margin = .005 * band if margin_pu is None else margin_pu
    if not 0 <= margin < band / 2:
        raise ValueError("invalid planning reserve")
    if adaptive:
        reference = radial_point_observation(grid, p, q, branch_powers=True)
        room = min(grid.voltage_max_pu - max(reference.voltage_pu),
                   min(reference.voltage_pu) - grid.voltage_min_pu)
        margin = min(margin, max(0., room * .75))

    def assess(x):
        key = tuple(x)
        if key not in cache:
            net = list(q)
            for node, value in zip(locations, x, strict=True):
                net[node] -= value
            flow = radial_point_observation(grid, p, tuple(net), branch_powers=True)
            residuals = [
                *(v - grid.voltage_min_pu - margin for v in flow.voltage_pu),
                *(grid.voltage_max_pu - v - margin for v in flow.voltage_pu),
                *(b.rating_mva - max(u, v) for b, u, v in
                  zip(grid.branches, flow.sending_mva, flow.receiving_mva, strict=True)),
                *(flow.receiving_p_mw[i] for i in roots),
                flow.pcc_p_mw - grid.pcc_min_mw, grid.pcc_max_mw - flow.pcc_p_mw,
            ]
            # Keep feeders separate. Penalizing aggregate Q when the upstream
            # limit is inactive can create opposing reactive flows on other lines.
            upstream = flow.pcc_q_mvar**2 if grid.enforce_power_factor else 0.
            score = (fsum(flow.receiving_q_mvar[i] ** 2 for i in roots)
                     + upstream + .01 * (flow.pcc_p_mw - fsum(p))
                     + .0001 * float(x @ x))
            cache[key] = score, np.array(residuals)
        return cache[key]

    # Epigraph variables avoid the nondifferentiable absolute value of Q
    # changes when one SVG stays idle and the others exhaust the ramp.
    n = len(axes)
    start = np.zeros_like(trial) if adaptive else trial

    def constraints(point):
        change, movement = point[:n], point[n:]
        return np.r_[assess(change)[1], movement-change, movement+change, budget-sum(movement)]

    result = minimize(lambda z: assess(z[:n])[0], np.r_[start, abs(start)],
                      bounds=bounds + [(0., budget)]*n, method="SLSQP",
                      constraints={"type": "ineq", "fun": constraints},
                      options={"maxiter": 40, "ftol": 1e-10})
    if (not result.success or not np.all(np.isfinite(result.x))
            or np.min(constraints(result.x)) < -1e-9):
        if not adaptive:
            return voltage_dispatch(domain, forecast, observation, roots, axes, budget, trial, adaptive=True, margin_pu=margin_pu)
        zero = np.zeros_like(trial)
        gap = assess(zero)[1]
        print("unresolved SVG adjustment", result.message, "budget", budget,
              "minimum at unchanged Q", float(min(gap)), "row", int(np.argmin(gap)),
              "minimum proposed", float(min(constraints(result.x))), flush=True)
        if min(gap) >= 0:
            return zero
        raise ValueError(f"no feasible voltage-aware adjustment: {result.message}")
    return result.x[:n]


def svg_path(model, axes, opening, proposal):
    selected = model.model_copy(update={
        "resources": tuple(model.resources[i] for i in axes), "storages": (),
    })
    initial = MultiDeviceState(p_mw=(0.,)*len(axes), q_mvar=tuple(opening.q_mvar[i] for i in axes),
                               storage_energy_mwh={})
    return proposal, sample_device_path(selected, initial, proposal)


def nominal_q(model, axes, previous, command):
    return tuple(float(device_response(F(old), command.q_mvar[i], model.alpha_q, model.settling_resolution))
                 for old, i in zip(previous, axes, strict=True))


def restore_path(model, axes, opening, target):
    commands = []
    for i, q in zip(axes, target, strict=True):
        limits = model.resources[i].q
        commands.append(held_command_for_endpoint(
            opening.q_mvar[i], q, model.alpha_q, model.settling_resolution,
            command_bounds=(limits.low, limits.high),
        ))
    proposal = TubeCommand(p_mw=(0.,)*len(axes), q_mvar=tuple(commands))
    return svg_path(model, axes, opening, proposal)


def select(domain, roots, axes, opening, command, observation, *, margin_pu=None):
    model, grid = domain.devices, domain.network
    alpha = model.alpha_q
    normal = tuple(
        float(device_response(F(q), u, alpha, model.settling_resolution)) if i not in axes else q
        for i, (q, u) in enumerate(zip(opening.q_mvar, command.q_mvar, strict=True))
    )
    # Only the current observation and released command enter this calculation.
    forecast = opening.model_copy(update={"q_mvar": normal})
    flow = point(grid, exact_net(domain, observation, forecast))
    remaining = max(0., model.aggregate_q_ramp_mvar - len(axes) * model.settling_resolution
                    - fsum(abs(a-b) for a, b in zip(normal, opening.q_mvar, strict=True)))
    changes = {}
    for root, devices in roots.items():
        request = flow.receiving_q_mvar[root]
        room = {}
        for i in devices:
            d = model.resources[i]
            lo, hi = max(-d.s_mva, d.q.low), min(d.s_mva, d.q.high)
            headroom = hi - normal[i] if request > 0 else normal[i] - lo
            room[i] = max(0., headroom * alpha)
        changes.update(distribute(room, request))
    total = fsum(map(abs, changes.values()))
    ratio = min(1., remaining / total) if total else 0.
    desired = voltage_dispatch(domain, forecast, observation, roots, axes, remaining,
                               np.array([ratio * changes.get(i, 0.) for i in axes]), margin_pu=margin_pu)
    proposal = TubeCommand(p_mw=(0.,)*len(axes), q_mvar=tuple(
        normal[i] + float(move) / alpha for i, move in zip(axes, desired, strict=True)
    ))
    return svg_path(model, axes, opening, proposal)


def recoverable_move(model, axes, opening, command, reference, proposed, following):
    """Reserve a one-step return to the published SVG trajectory after a correction."""
    other = tuple(i for i in range(len(model.resources)) if i not in axes)
    non_svg = tuple(opening.q_mvar[i] for i in other)
    nominal = nominal_q(model, other, non_svg, command)
    next_nominal = nominal_q(model, other, nominal, following)
    target = nominal_q(model, axes, reference, following)
    base = tuple(held_command_for_endpoint(
        opening.q_mvar[i], q, model.alpha_q, model.settling_resolution,
        command_bounds=(model.resources[i].q.low, model.resources[i].q.high),
    ) for i, q in zip(axes, reference, strict=True))

    def movement(a, b):
        return sum((abs(F(x)-F(y)) for x, y in zip(a, b, strict=True)), F(0))

    for fraction in (1., .75, .5, .25, .125, .0625, 0.):
        trial = proposed.model_copy(update={"q_mvar": tuple(
            a + fraction*(b-a) if fraction else a
            for a, b in zip(base, proposed.q_mvar, strict=True)
        )})
        try:
            _, path = svg_path(model, axes, opening, trial)
            endpoint = path.samples[-1].state.q_mvar
            recovery = replace_svg(opening, axes, endpoint)
            _, back = restore_path(model, axes, recovery, target)
        except ValueError:
            continue
        limit = F(model.aggregate_q_ramp_mvar)
        if (movement(path.samples[0].state.q_mvar, endpoint) + movement(non_svg, nominal) <= limit
                and movement(endpoint, back.samples[-1].state.q_mvar) + movement(nominal, next_nominal) <= limit):
            return trial, path
    raise ValueError("no recoverable SVG correction within the next published command")


def replace_svg(original, axes, q):
    powers = list(original.q_mvar)
    for i, value in zip(axes, q, strict=True):
        if original.p_mw[i] != 0:
            raise ValueError("experiment requires purely reactive SVG operation")
        powers[i] = value
    return original.model_copy(update={"q_mvar": tuple(powers)})


def summarize(grid, roots, rows):
    def meter(data, minimum):
        p = fsum(max(0., x) for x, _ in data)
        q = fsum(abs(y) for _, y in data)
        warnings = [i for i, (x, y) in enumerate(data) if x < minimum * hypot(x, y)]
        return dict(import_mwh=p/3600, min_mw=min(x for x, _ in data), abs_q_mvarh=q/3600,
                    pf=p/hypot(p, q) if p or q else None, warning_seconds=len(warnings),
                    warning_minutes=len({i//60 for i in warnings}), threshold=minimum)

    return dict(
        pcc=meter([(r.pcc_p_mw, r.pcc_q_mvar) for r in rows], grid.pf_min),
        pcc_at_090=meter([(r.pcc_p_mw, r.pcc_q_mvar) for r in rows], .90),
        feeders={grid.buses[grid.branches[i].child]:
                 meter([(r.receiving_p_mw[i], r.receiving_q_mvar[i]) for r in rows], .90) for i in roots},
    )


def replay(domain, records, start, *, reset_minutes=None, margin_pu=None, maximum_bisections=0):
    model, grid = domain.devices, domain.network
    axes = tuple(i for i, d in enumerate(model.resources) if d.kind == "svg")
    if not axes or model.step_minutes != 1:
        raise ValueError("requires one-minute SVG model")
    subtrees = downstream_buses(grid)
    roots = {i: [j for j in axes if grid.buses.index(model.resources[j].bus) in subtrees[i]]
             for i, line in enumerate(grid.branches) if line.parent == grid.slack}
    prior = None
    base, trial, commands = [], [], []
    bounds = SupplyBounds(grid, maximum_bisections=maximum_bisections)
    closing = []
    peak = 0.
    if len(records) < 3 or domain.finite_backup is None:
        raise ValueError("requires a published schedule and two recovery minutes")
    original = tuple(records[0].before.q_mvar[i] for i in axes)
    period = len(records) if reset_minutes is None else reset_minutes
    if period < 3 or len(records) % period:
        raise ValueError("recovery periods must divide the window and include one control minute")
    stop = start + period
    target = None
    for minute, s in enumerate(records, start):
        trace = s.simulation
        if (s.step != minute or s.external_continuation != "certified" or trace is None
                or trace.external is None or trace.external.bus_ids != grid.buses
                or trace.external.resource_ids != tuple(d.resource_id for d in model.resources)
                or (isinstance(trace.device, MultiDevicePathTrace) and trace.device.interventions)
                or (not isinstance(trace.device, MultiDevicePathTrace)
                    and trace.device.resource_ids != trace.external.resource_ids)
                or trace.device.step_seconds != 1 or len(trace.device.samples) != 61
                or trace.device.samples[0].state != s.before or trace.device.samples[-1].state != s.after):
            raise ValueError(f"incomplete native minute {minute}")
        opening = prior or s.before
        if tuple(s.before.q_mvar[i] for i in axes) != original:
            raise ValueError("discontinuous original SVG state")
        original = nominal_q(model, axes, original, s.command)
        if minute == stop - 2:
            # Only the already published next command is used to plan recovery.
            target = nominal_q(model, axes, original, domain.finite_backup.commands[minute + 1])
        if target is None:
            proposal, path = select(domain, roots, axes, opening, s.command, trace.external.samples[0], margin_pu=margin_pu)
            proposal, path = recoverable_move(
                model, axes, opening, s.command, original, proposal, domain.finite_backup.commands[minute+1],
            )
        else:
            proposal, path = restore_path(model, axes, opening, original if minute == stop-2 else target)
        commands.append(proposal.q_mvar)
        rows = []
        for t, (d, x, sample) in enumerate(zip(
                trace.device.samples, trace.external.samples, path.samples, strict=True)):
            revised = replace_svg(d.state, axes, sample.state.q_mvar)
            if t == 0 and revised != opening:
                raise ValueError("discontinuous minute opening")
            if t:
                step = sum((abs(F(a) - F(b)) for a, b in
                           zip(prior.q_mvar, revised.q_mvar, strict=True) if a != b), F(0))
                if step > F(model.aggregate_q_ramp_mvar)/60 + F("1e-12"):
                    raise ValueError(f"aggregate Q movement at {minute}/{t}")
                peak = max(peak, float(step * 60))
            prior = revised
            rows.append(exact_net(domain, x, revised))
            if t < 60:
                base.append(point(grid, exact_net(domain, x, d.state)))
                trial.append(point(grid, rows[-1]))
        try:
            bounds.add(rows)
        except ValueError:
            for label, points in [("base", base[-60:]), ("trial", trial[-60:])]:
                print(label, minute, min(min(r.voltage_pu) for r in points),
                      max(max(r.voltage_pu) for r in points), points[0].pcc_q_mvar,
                      points[-1].pcc_q_mvar, flush=True)
            raise
        if tuple(s.after.q_mvar[i] for i in axes) != original:
            raise ValueError("original SVG response differs from nominal command")
        if trace.external.closing_load is not None:
            check = SupplyBounds(grid)
            check.add([exact_net(domain, trace.external.closing_load, prior)] * 61)
            if check.direction_unproven or (grid.enforce_power_factor and (check.low_pf or check.uncertain_pf)):
                raise ValueError(f"uncertified closing point at {minute}")
            closing.append(dict(minute=minute, floors=check.floor, voltage=(check.voltage_min, check.voltage_max)))
        if minute + 1 == stop:
            if prior != s.after:
                raise ValueError("exact recovery to the scheduled boundary failed")
            stop += period
            target = None
    if prior != records[-1].after:
        raise ValueError("exact recovery to the archived boundary failed")
    if bounds.direction_unproven or (grid.enforce_power_factor and (bounds.low_pf or bounds.uncertain_pf)):
        raise ValueError("unverified receiving direction or mandatory power factor")
    return dict(reference=summarize(grid, roots, base), revised=summarize(grid, roots, trial),
                margin_pu=margin_pu, closing=closing,
                maximum_bisections=maximum_bisections, refined_seconds=bounds.refined_seconds,
                exact_terminal_recovery=True, recovery_minutes=2, reset_minutes=period,
                monitored=bounds.report(), svg_axes=axes, commands=commands,
                peak_q_mvar_per_minute=peak, terminal_q_mvar=prior.q_mvar)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("audit", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--starts", nargs="+", type=int, required=True)
    parser.add_argument("--minutes", type=int, required=True)
    parser.add_argument("--margin-pu", type=float)
    parser.add_argument("--maximum-bisections", type=int, default=0)
    args = parser.parse_args()
    proof = json.loads(args.audit.read_bytes())
    raw = args.plan.read_bytes()
    if (sha256(raw).hexdigest() != proof["plan_sha256"] or args.minutes < 1 or min(args.starts) < 0
            or len(set(args.starts)) != len(args.starts)):
        raise ValueError("invalid study inputs")
    domain = UnifiedDomain.model_validate(json.loads(raw)["domain"])
    pending = {t for start in args.starts for t in range(start, start + args.minutes)}
    selected = {}
    with args.archive.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != proof["archive_sha256"]:
            raise ValueError("unverified archive")
    with gzip.open(args.archive, "rb") as stream:
        for minute, line in enumerate(stream):
            if minute in pending:
                selected[minute] = SingleNativeMinute.model_validate_json(line).step
                if len(selected) == len(pending):
                    break
    runs = {}
    for start in args.starts:
        runs[start] = replay(domain, [selected[t] for t in range(start, start+args.minutes)], start,
                             margin_pu=args.margin_pu, maximum_bisections=args.maximum_bisections)
        print(start, runs[start]["revised"]["pcc"], flush=True)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(dict(scope="offline_fixed_non_svg_exact_terminal_reset", runs=runs, minutes=args.minutes,
                       archive_sha256=proof["archive_sha256"], plan_sha256=proof["plan_sha256"],
                       source_sha256=source_digest(), dependencies={
                           k: sha256(Path(__file__).with_name(k + ".py").read_bytes()).hexdigest()
                           for k in ("feeder_svg_replay", "continuous_supply", "audit_cluster_native_pcc")
                       }), stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
