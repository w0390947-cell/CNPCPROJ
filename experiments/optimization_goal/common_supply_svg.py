"""Offline multi-area SVG response to an announced ramp on a shared upstream equivalent."""

import argparse
import json
from hashlib import sha256
from fractions import Fraction
from math import fsum, hypot, sqrt, nextafter, inf
from pathlib import Path
from time import perf_counter

import numpy as np
from scipy.optimize import linprog

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.resources.api import (
    device_response,
    held_command_for_endpoint,
    propagate_device_command,
    sample_device_path,
)
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .audit_cluster_exchange_request import read_evidence
from .common_supply_exchange import assess, demands, mapping, merge


def scores(grid, regions, axes, p, q):
    flow = radial_point_observation(grid, tuple(p), tuple(q), branch_powers=True)
    v = np.array(flow.voltage_pu)
    bounds = [
        b.rating_mva - max(x, y)
        for b, x, y in zip(
            grid.branches, flow.sending_mva, flow.receiving_mva, strict=True
        )
    ]

    def limits(g, active, reactive):
        bounds.extend((active - g.pcc_min_mw, g.pcc_max_mw - active))
        if g.enforce_power_factor:
            cap = 0.96 * active * sqrt(1 / g.pf_min**2 - 1)
            bounds.extend((cap - reactive, cap + reactive))

    limits(grid, flow.pcc_p_mw, flow.pcc_q_mvar)
    for region, (_, start) in zip(regions, axes, strict=True):
        g = region.network
        roots = [start + j for j, b in enumerate(g.branches) if b.parent == g.slack]
        bounds.extend(
            flow.receiving_p_mw[start + j] for j in region.required_receiving_branches
        )
        limits(
            g,
            fsum(flow.sending_p_mw[j] for j in roots),
            fsum(flow.sending_q_mvar[j] for j in roots),
        )
    return np.r_[v - grid.voltage_min_pu, grid.voltage_max_pu - v, bounds]


def adjust(
    grid,
    axes,
    regions,
    models,
    states,
    commands,
    observations,
    nominal,
    preview,
    return_room,
    *,
    sensitivity=None,
):
    """Linearize endpoint AC margins. Local absolute changes consume each area's own ramp budget."""
    p = np.zeros(len(grid.buses))
    q = np.zeros_like(p)
    controls = []
    budgets = []
    for i, (region, (ids, _), model, state, command, obs) in enumerate(
        zip(regions, axes, models, states, commands, observations, strict=True)
    ):
        g = region.network
        end = propagate_device_command(model, state, command)
        for k, u, w in zip(ids, obs.load_p_mw, obs.load_q_mvar, strict=True):
            p[k] += u.low
            q[k] += w.low
        if (
            obs.load_p_mw[g.slack].low
            or obs.load_q_mvar[g.slack].low
            or g.shunt_q_mvar[g.slack]
        ):
            raise ValueError("requires passive regional upstream terminals")
        budget = model.aggregate_q_ramp_mvar
        for j, d in enumerate(model.resources):
            index = ids[g.buses.index(d.bus)]
            if index == 1:
                raise ValueError("resource at merged terminal")
            p[index] -= end.p_mw[j]
            if d.kind == "svg":
                old = state.q_mvar[j]
                q[index] -= old
                cap = sqrt(max(0.0, d.s_mva**2 - command.p_mw[j] ** 2))
                controls.append(
                    (
                        i,
                        j,
                        index,
                        model.alpha_q * (max(d.q.low, -cap) - old),
                        model.alpha_q * (min(d.q.high, cap) - old),
                        nominal[i].q_mvar[j] - old,
                    )
                )
            else:
                q[index] -= end.q_mvar[j]
                budget -= abs(end.q_mvar[j] - state.q_mvar[j])
        budgets.append(max(0.0, budget - 1e-6))
    n = len(controls)
    if not n:
        raise ValueError("no SVG controls")

    def assess_delta(x):
        net = q.copy()
        for v, c in zip(x, controls, strict=True):
            net[c[2]] -= v
        return scores(grid, regions, axes, p, net)

    # delta, |delta|, |delta-retained|, residual voltage gap
    constraints = []
    rhs = []
    for j, c in enumerate(controls):
        for sign in (-1.0, 1.0):
            for block, center in ((1, 0.0), (2, c[-1])):
                row = np.zeros(3 * n + 1)
                row[j], row[block * n + j] = sign, -1.0
                constraints.append(row)
                rhs.append(sign * center)
    for i, budget in enumerate(budgets):
        row = np.zeros(3 * n + 1)
        row[n : 2 * n] = [c[0] == i for c in controls]
        constraints.append(row)
        rhs.append(budget)
        deviation = np.zeros(3 * n + 1)
        deviation[2 * n : 3 * n] = [c[0] == i for c in controls]
        constraints.append(deviation)
        rhs.append(return_room[i])
    variable_bounds = [
        (min(0.0, c[3] + 1e-7), max(0.0, c[4] - 1e-7)) for c in controls
    ] + [(0.0, None)] * (2 * n + 1)
    objective = np.r_[np.zeros(n), np.full(n, 0.01), np.ones(n), 1e5]
    delta = np.zeros(n)
    volt = 2 * len(grid.buses)
    last = None
    for _ in range(4):
        at = assess_delta(delta)
        if sensitivity is None:
            derivative = np.column_stack(
                [
                    (assess_delta(delta + direction * 1e-4) - at) / 1e-4
                    for direction in np.eye(n)
                ]
            )
        else:
            derivative = sensitivity(grid, regions, axes, p, q, controls, delta, at)
        matrix = np.zeros((len(at), 3 * n + 1))
        matrix[:, :n] = -derivative
        matrix[:volt, -1] = -1.0
        margins = at - derivative @ delta
        margins[:volt] -= 0.0005
        # Reserve an extra cycle of headroom only on a continuing excursion.
        # The announcement describes the source, never future load realizations.
        current = grid.slack_voltage_pu
        if preview > current >= 1.0:
            margins[volt // 2 : volt] -= 0.75 * (preview - current)
        if preview < current <= 1.0:
            margins[: volt // 2] -= 0.75 * (current - preview)
        margins[volt:] -= 1e-5
        result = linprog(
            objective,
            A_ub=np.vstack((constraints, matrix)),
            b_ub=np.r_[rhs, margins],
            bounds=variable_bounds,
            method="highs",
        )
        if not result.success:
            if last is None:
                raise ValueError(result.message)
            break
        delta = result.x[:n]
        actual = assess_delta(delta)
        if min(actual[volt:]) >= 0:
            last = delta.copy()
            if min(actual[:volt]) >= 0.00045:
                break
    if last is None:
        raise ValueError("unresolved endpoint power, capacity or PF")
    q_commands = [list(c.q_mvar) for c in commands]
    for (i, j, _, _, _, desired), movement in zip(controls, last, strict=True):
        m = models[i]
        opening = states[i].q_mvar[j]
        d = m.resources[j]
        endpoint = (
            nominal[i].q_mvar[j]
            if abs(desired - movement) < 1e-9
            else opening + float(movement)
        )
        q_commands[i][j] = held_command_for_endpoint(
            opening,
            endpoint,
            m.alpha_q,
            m.settling_resolution,
            command_bounds=(d.q.low, d.q.high),
        )
    return tuple(
        c.model_copy(update={"q_mvar": tuple(values)})
        for c, values in zip(commands, q_commands, strict=True)
    )


def prepare_return_rounding(model, opening, command, following, terminal):
    """Look for nearby legal first commands with an exactly reachable published return."""
    q = list(command.q_mvar)
    for j, d in enumerate(model.resources):
        if d.kind != "svg":
            continue
        target = terminal.q_mvar[j]
        bounds = following.resources[j].q
        down = up = q[j]

        def candidates():
            nonlocal down, up
            yield q[j]
            for _ in range(64):
                down = nextafter(down, -inf)
                up = nextafter(up, inf)
                yield down
                yield up

        for trial in candidates():
            if not d.q.low <= trial <= d.q.high:
                continue
            middle = float(
                device_response(
                    Fraction(opening.q_mvar[j]),
                    trial,
                    model.alpha_q,
                    model.settling_resolution,
                )
            )
            inverse = held_command_for_endpoint(
                middle,
                target,
                following.alpha_q,
                following.settling_resolution,
                command_bounds=(bounds.low, bounds.high),
            )
            if (
                bounds.low <= inverse <= bounds.high
                and float(
                    device_response(
                        Fraction(middle),
                        inverse,
                        following.alpha_q,
                        following.settling_resolution,
                    )
                )
                == target
            ):
                q[j] = trial
                break
    return command.model_copy(update={"q_mvar": tuple(q)})


def annotate(point, domain):
    powers = {"joint": (point["p"], point["q"]), **point["regions"]}
    thresholds = {
        "joint": domain.pf_target,
        **{r.region: r.network.pf_min for r in domain.regions},
    }
    for name, (p, q) in powers.items():
        if p < thresholds[name] * hypot(p, q):
            point["issues"].append(name + "/instant_pf")


def simulate(ref, terminals, voltage):
    domain = ref.domain
    regions = domain.regions
    states = ref.steps[0].before
    nominal = states
    profile = [1 + (voltage - 1) * v for v in (0.0, 1 / 3, 2 / 3, 1.0, 1.0, 0.5, 0.0)]
    if len(ref.steps) != len(profile) - 1:
        raise ValueError("six complete minutes required")
    controls = []
    records = []
    for k, step in enumerate(ref.steps):
        models = tuple(cluster_model_at(r, k) for r in regions)
        grid, axes = merge(domain, 0.12, profile[k + 1])
        if (
            step.source != "backup"
            or step.commands != ref.initial_continuation.commands[k]
        ):
            raise ValueError("only the prepublished backup may be used")
        started = perf_counter()
        nominal = tuple(
            propagate_device_command(m, s, c)
            for m, s, c in zip(models, nominal, step.commands, strict=True)
        )
        room = [0.0] * len(regions)
        future = list(nominal)
        for j in range(k + 1, len(ref.steps)):
            for i, region in enumerate(regions):
                m = cluster_model_at(region, j)
                following = propagate_device_command(
                    m, future[i], ref.initial_continuation.commands[j][i]
                )
                used = fsum(
                    abs(x - y)
                    for x, y in zip(following.q_mvar, future[i].q_mvar, strict=True)
                )
                room[i] += max(0.0, m.aggregate_q_ramp_mvar - used - 1e-5)
                future[i] = following
        try:
            selected = adjust(
                grid,
                axes,
                regions,
                models,
                states,
                step.commands,
                step.observed,
                nominal,
                profile[min(k + 2, len(profile) - 1)],
                room,
            )
            if k == len(ref.steps) - 2:
                selected = tuple(
                    prepare_return_rounding(
                        m, s, c, cluster_model_at(region, k + 1), target
                    )
                    for m, s, c, region, target in zip(
                        models, states, selected, regions, future, strict=True
                    )
                )
            paths = [
                sample_device_path(m, s, c)
                for m, s, c in zip(models, states, selected, strict=True)
            ]
        except ValueError as error:
            return dict(
                profile=profile,
                failed_minute=k,
                reason=str(error),
                commands=controls,
                records=records,
            )
        controls.append(
            dict(
                seconds=perf_counter() - started,
                commands=[c.model_dump(mode="json") for c in selected],
            )
        )
        states = tuple(t.samples[-1].state for t in paths)
        for t in range(61):
            source = profile[k] + (profile[k + 1] - profile[k]) * t / 60
            network = grid.model_copy(update={"slack_voltage_pu": source})
            original = demands(domain, step, t)
            modified = [(list(p), list(q)) for p, q in original]
            for i, (region, record, path) in enumerate(
                zip(regions, step.simulation, paths, strict=True)
            ):
                old = record.device.samples[t].state
                new = path.samples[t].state
                if (
                    new.p_mw != old.p_mw
                    or new.storage_energy_mwh != old.storage_energy_mwh
                ):
                    raise ValueError("non-SVG active power or energy changed")
                for j, d in enumerate(region.devices.resources):
                    change = new.q_mvar[j] - old.q_mvar[j]
                    if change:
                        if d.kind != "svg":
                            raise ValueError("unintended non-SVG adjustment")
                        modified[i][1][region.network.buses.index(d.bus)] -= change
            pair = []
            for data in (original, modified):
                point = assess(
                    network, axes, regions, terminals, data, t in (0, 30, 60)
                )
                annotate(point, domain)
                pair.append(point)
            records.append(
                dict(
                    minute=k,
                    second=t,
                    source=source,
                    baseline=pair[0],
                    response=pair[1],
                )
            )
    return dict(
        profile=profile,
        commands=controls,
        records=records,
        exact_device_return=states == ref.steps[-1].after,
    )


def run(report, folder, prepared, studies, revision):
    info = json.loads(report.read_bytes())
    if info["revision"] != revision or info["source_sha256"] != source_digest():
        raise ValueError("case mismatch")
    expected = info["capture_sha256"]
    capture = next(
        p
        for p in report.parent.glob("*.horizon-4.safety.json")
        if sha256(p.read_bytes()).hexdigest() == expected
    )
    ref = read_evidence(capture, expected)
    terminals = mapping(ref.domain, prepared, studies)
    for voltage in (1.02, 0.98):
        result = simulate(ref, terminals, voltage)
        result.update(
            scope="hypothetical_common_supply_announced_ramp_offline_endpoint_dispatch",
            case=revision,
            source=source_digest(),
            capture=expected,
            scripts={
                name: sha256(
                    Path(__file__).with_name(name + ".py").read_bytes()
                ).hexdigest()
                for name in (
                    "common_supply_exchange",
                    "screen_tie_transfer",
                    "common_supply_svg",
                )
            },
        )
        with (folder / f"{report.stem}-{voltage}.json").open(
            "x", encoding="utf8"
        ) as stream:
            json.dump(result, stream, allow_nan=False)
        print(
            report.stem,
            voltage,
            result.get("reason", ""),
            [
                sum(bool(row[key]["issues"]) for row in result["records"])
                for key in ("baseline", "response")
            ],
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    args.folder.mkdir(exist_ok=True)
    frozen, profiles, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    studies = {n: v.study for n, v in profiles.profiles}
    for report in args.reports:
        run(report, args.folder, prepared, studies, frozen.revision)
