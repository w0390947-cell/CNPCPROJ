"""Offline late-cycle renewable and SVG correction with a one-minute exact return."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import numpy as np

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.resources.api import (
    command_for_actuator_segment,
    execute_tube_command,
    sample_actuator_segment,
    sample_device_path,
)
from oilfield_energy.modules.resources.contracts import MultiDeviceState
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from .audit_cluster_exchange_request import read_evidence
from .backtest_exchange_prediction import flow
from .continuous_supply import SupplyBounds, exact_net


def single(s, j):
    return MultiDeviceState(
        p_mw=(s.p_mw[j],), q_mvar=(s.q_mvar[j],), storage_energy_mwh={}
    )


def replace_axis(state, index, selected):
    def change(values, new):
        return (*values[:index], new, *values[index + 1 :])

    return state.model_copy(
        update={
            "p_mw": change(state.p_mw, selected.p_mw[0]),
            "q_mvar": change(state.q_mvar, selected.q_mvar[0]),
        }
    )


def reconstruct(models, initial, basis, terminal, j, axis, shift, cut):
    first, last = models
    split = single(basis[cut], j)
    start = single(initial, j)
    halfway, opening = command_for_actuator_segment(first, (j,), cut, start, split)
    p, q = basis[60].p_mw[j], basis[60].q_mvar[j]
    revised = MultiDeviceState(
        p_mw=(p + (shift if axis == 0 else 0),),
        q_mvar=(q + (shift if axis == 1 else 0),),
        storage_energy_mwh={},
    )
    end, revision = command_for_actuator_segment(
        first, (j,), 60 - cut, halfway, revised, exact=not shift
    )
    target = single(terminal, j)
    _, recovery = command_for_actuator_segment(last, (j,), 60, end, target)
    return end, (opening, revision, recovery)


def opening(region, k, step, following):
    models = tuple(cluster_model_at(region, k + i) for i in range(2))
    path = sample_device_path(models[0], step[0], step[1])
    basis = tuple(s.state for s in path.samples)
    final = execute_tube_command(models[1], basis[-1], following)
    return models, basis, final


def prepare(paths, cut):
    """Commit the same opening and loss-of-telemetry continuation for every scenario."""
    fallback = {}
    for i, (models, basis, terminal) in enumerate(paths):
        for j, r in enumerate(models[0].resources):
            if r.kind not in ("wind", "svg"):
                continue
            try:
                end, cmds = reconstruct(models, basis[0], basis, terminal, j, 0, 0, cut)
            except ValueError:
                continue
            if end != single(basis[60], j):
                raise ValueError("fallback endpoint differs")
            fallback[i, j] = cmds
    return fallback


def revise(regions, paths, forecast, target, fallback, cut):
    states = [item[1][-1] for item in paths]

    def exchange(i, s):
        return flow(regions[i], s, *forecast[i])

    values = [exchange(i, s) for i, s in enumerate(states)]
    edits = {}
    for axis, kind in enumerate(("wind", "svg")):
        margin = np.sum(values, axis=0) - target
        offers = []
        for i, (models, basis, terminal) in enumerate(paths):
            first, last = models
            for j, d in enumerate(first.resources):
                if d.kind != kind or (i, j) not in fallback:
                    continue
                if axis == 0:
                    start = basis[cut].p_mw[j]
                    nominal = basis[60].p_mw[j]
                    up = min(d.p.high - start, d.ramp_p_mw * (60 - cut) / 60)
                    down = min(start - d.p.low, d.ramp_p_mw * (60 - cut) / 60)
                    room = (
                        start + up - nominal
                        if margin[axis] > 0
                        else nominal - start + down
                    )
                else:
                    room = first.aggregate_q_ramp_mvar * (60 - cut) / 60
                if room > 1e-7:
                    offers.append((-room, i, j))
        for neg_room, i, j in sorted(offers):
            error = (np.sum(values, axis=0) - target)[axis]
            if abs(error) < 5e-5:
                break
            models, basis, terminal = paths[i]
            amount = np.sign(error) * min(abs(error), -neg_room * 0.999)
            for multiplier in (1, 0.75, 0.5, 0.25, 0.125):
                try:
                    endpoint, commands = reconstruct(
                        models,
                        basis[0],
                        basis,
                        terminal,
                        j,
                        axis,
                        float(multiplier * amount),
                        cut,
                    )
                    trial = replace_axis(states[i], j, endpoint)
                    for m, initial, end, seconds in (
                        (models[0], basis[cut], trial, 60 - cut),
                        (models[1], trial, terminal, 60),
                    ):
                        used = sum(
                            abs(F(x) - F(y))
                            for x, y in zip(initial.q_mvar, end.q_mvar, strict=True)
                        )
                        if used > F(m.aggregate_q_ramp_mvar) * seconds / 60:
                            raise ValueError("ramp budget")
                    power = exchange(i, trial)
                except ValueError:
                    continue
                if abs(error + power[axis] - values[i][axis]) >= abs(error):
                    continue
                values[i] = power
                states[i] = trial
                edits[i, j] = commands
                break
    return edits, np.sum(values, axis=0) - target


def replay(pair, jobs, opening_state, first_cmd, second_cmd, terminal, cut):
    first, second = pair
    original = sample_device_path(first, opening_state, first_cmd)
    states = [s.state for s in original.samples]
    restore = second_cmd
    for j, commands in jobs.items():
        a = sample_actuator_segment(
            first, (j,), single(opening_state, j), commands[0], cut
        )
        b = sample_actuator_segment(first, (j,), a[-1], commands[1], 60 - cut)
        for t, s in enumerate((*a[:-1], *b)):
            states[t] = replace_axis(states[t], j, s)
        restore = replace_axis(restore, j, commands[2])
    for start, end in ((0, cut), (cut, 60)):
        q = sum(
            abs(F(x) - F(y))
            for x, y in zip(states[start].q_mvar, states[end].q_mvar, strict=True)
        )
        if q > F(first.aggregate_q_ramp_mvar) * (end - start) / 60:
            raise ValueError("combined Q rate")
    restored = sample_device_path(second, states[-1], restore)
    if restored.samples[-1].state != terminal:
        raise ValueError("terminal not reproduced")
    return states, [s.state for s in restored.samples]


def disturbance(obs, offset, fraction, shape):
    start, peak, stop = shape
    scale = 1 + float(fraction) * max(
        0, min((offset - start) / (peak - start), (stop - offset) / (stop - peak))
    )
    return obs.model_copy(
        update={
            key: tuple(scale * x for x in getattr(obs, key))
            for key in ("load_p_mw", "load_q_mvar")
        }
    )


def execute(trial, k, target, fraction, shape, cut, lookback):
    a, b = trial.steps[k : k + 2]
    regions = trial.domain.regions
    paths = [
        opening(r, k, (s, c), d)
        for r, s, c, d in zip(regions, a.before, a.commands, b.commands, strict=True)
    ]
    if any(
        basis[60] != a.after[i] or terminal != b.after[i]
        for i, (_, basis, terminal) in enumerate(paths)
    ):
        raise ValueError("nominal command mismatch")
    fallback = prepare(paths, cut)
    decision = cut - 2
    if not 1 <= lookback <= decision or not cut < 60:
        raise ValueError("unavailable measurement clock")
    measured = [
        tuple(
            disturbance(t.external.samples[j], j, fraction, shape)
            for j in (decision - lookback, decision)
        )
        for t in a.simulation
    ]
    start = perf_counter()
    forecast = [
        tuple(
            np.asarray(getattr(y, key))
            + ((60 - decision) / lookback)
            * (np.asarray(getattr(y, key)) - np.asarray(getattr(x, key)))
            for key in ("load_p_mw", "load_q_mvar")
        )
        for x, y in measured
    ]
    edits, predicted = revise(regions, paths, forecast, target, fallback, cut)
    if any(v[0] != fallback[key][0] for key, v in edits.items()):
        raise ValueError("retrospective opening change")
    elapsed = perf_counter() - start
    totals = [np.zeros(2), np.zeros(2)]
    checks = {}
    failed = []
    for i, (r, (models, basis, terminal)) in enumerate(
        zip(regions, paths, strict=True)
    ):
        jobs = {j: cmd for (index, j), cmd in (fallback | edits).items() if i == index}
        sequences = replay(
            models, jobs, a.before[i], a.commands[i], b.commands[i], terminal, cut
        )
        proof = SupplyBounds(r.network)
        for minute, (s, states) in enumerate(zip((a, b), sequences, strict=True)):
            rows = []
            for t, (device, obs) in enumerate(
                zip(states, s.simulation[i].external.samples, strict=True)
            ):
                obs = disturbance(obs, minute * 60 + t, fraction, shape)
                for j, d in enumerate(models[minute].resources):
                    if (
                        d.kind in ("wind", "pv")
                        and device.p_mw[j] > obs.available_mw[j]
                    ):
                        failed.append(
                            [r.region, minute, t, d.resource_id, "availability"]
                        )
                if minute == 0 and t == 60:
                    for m, state in enumerate((basis[60], device)):
                        totals[m] += flow(r, state, obs.load_p_mw, obs.load_q_mvar)
                rows.append(exact_net(r, obs, device))
            proof.add(rows)
        checks[r.region] = proof.report()
        if proof.direction_unproven or proof.low_pf or proof.uncertain_pf:
            failed.append([r.region, "network"])
    return dict(
        shape=shape,
        fallback={
            f"{regions[i].region}/{j}": [v.model_dump(mode="json") for v in cmds]
            for (i, j), cmds in fallback.items()
        },
        fraction=float(fraction),
        screen_seconds=elapsed,
        forecast_error=predicted.tolist(),
        original_error=(totals[0] - target).tolist(),
        revised_error=(totals[1] - target).tolist(),
        exact_return=True,
        checks=checks,
        failures=failed,
        changes={
            f"{regions[i].region}/{j}": [v.model_dump(mode="json") for v in cmds]
            for (i, j), cmds in edits.items()
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--cut", type=int, default=45)
    parser.add_argument("--lookback", type=int, default=12)
    args = parser.parse_args()
    rows = {}
    for p in args.reports:
        raw = p.read_bytes()
        data = json.loads(raw)
        if (
            data["source_sha256"] != source_digest()
            or not data["terminal_equal"]
            or not data["exact_adoption"]
            or not data["restored"]
        ):
            raise ValueError("unverified response")
        ref = read_evidence(p.with_suffix(".safety.json"), data["safety_sha256"])
        cases = []
        scenarios = [(F(0), (30, 60, 90))]
        scenarios.extend(
            (F(n, 1000), shape)
            for shape in ((30, 60, 90), (21, 52, 90), (37, 68, 99), (48, 60, 90))
            for n in (-1, 1)
        )
        for fraction, shape in scenarios:
            try:
                row = execute(
                    ref,
                    data["opening_offset"],
                    np.array(data["target"]),
                    fraction,
                    shape,
                    args.cut,
                    args.lookback,
                )
                print(
                    p.stem,
                    fraction,
                    len(row["changes"]),
                    row["revised_error"],
                    len(row["failures"]),
                    flush=True,
                )
            except ValueError as e:
                row = dict(fraction=float(fraction), shape=shape, error=str(e))
                print(p.stem, fraction, str(e), flush=True)
            cases.append(row)
        rows[p.stem] = dict(report=sha256(raw).hexdigest(), cases=cases)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(
            dict(
                scope="offline_piecewise_trial_per_region_not_issued",
                cut=args.cut,
                lookback=args.lookback,
                scripts={
                    k: sha256(
                        Path(__file__).with_name(k + ".py").read_bytes()
                    ).hexdigest()
                    for k in (
                        "late_exchange_correction",
                        "continuous_supply",
                        "backtest_exchange_prediction",
                    )
                },
                source=source_digest(),
                rows=rows,
            ),
            stream,
            indent=2,
            allow_nan=False,
        )
