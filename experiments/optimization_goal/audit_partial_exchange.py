"""Replay independent receipt of atomic correction and return packets on holdout windows."""

import argparse
import gzip
import json
from fractions import Fraction as F
from hashlib import sha256
from itertools import product
from pathlib import Path

import numpy as np

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyStep
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .audit_late_exchange import certify
from .backtest_exchange_prediction import flow
from .holdout_late_exchange import setup, signals_to_json, telemetry
from .late_exchange_correction import disturbance, replay


def net_box(bus_count, indices, loads, no, yes):
    low = list(map(F, loads))
    high = low.copy()
    if len(low) != bus_count:
        raise ValueError("wrong bus count")
    for j, a, b in zip(indices, no, yes, strict=True):
        low[j] -= F(max(a, b))
        high[j] -= F(min(a, b))
    return tuple(
        PowerInterval(low=lower(a), high=upper(b))
        for a, b in zip(low, high, strict=True)
    )


def max_ramp(no, yes, start, stop):
    def delta(path):
        return [
            abs(F(a) - F(b))
            for a, b in zip(path[start].q_mvar, path[stop].q_mvar, strict=True)
        ]

    return sum(map(max, delta(no), delta(yes)), F())


def check_ramps(no, yes, model, cuts):
    limit = F(model.aggregate_q_ramp_mvar)
    for start, stop in cuts:
        if max_ramp(no, yes, start, stop) > limit * (stop - start) / 60:
            raise ValueError("mixed segment exceeds Q ramp")
    # Same per-sample roundoff allowance as the device replay.
    for t in range(60):
        if max_ramp(no, yes, t, t + 1) > limit / 60 + F("1e-12"):
            raise ValueError("mixed second exceeds Q ramp")


def regional_choices(points, edited, target, record):
    def residual(mask):
        total = np.zeros(2)
        for i, pair in enumerate(points):
            total += pair[int(i in mask)]
        return total - target

    for key, subset in (("original", ()), ("revised", edited)):
        if not np.allclose(residual(subset), record[key], atol=1e-11, rtol=0):
            raise ValueError("exchange mismatch")
    masks = [
        tuple(i for i, accepted in zip(edited, flags, strict=True) if accepted)
        for flags in product((False, True), repeat=len(edited))
    ]
    errors = np.asarray([residual(mask) for mask in masks])
    peak = np.max(abs(errors), axis=1)
    worst = int(np.argmax(peak))
    return dict(
        regions=edited,
        combinations=len(masks),
        within_both=int(np.sum(peak <= 0.002)),
        worst_received=masks[worst],
        worst_error=errors[worst].tolist(),
        max_absolute=np.max(abs(errors), axis=0).tolist(),
        errors=errors.tolist(),
    )


def verify(domain, steps, plan, record, k):
    paths, target, backup = plan
    signals = telemetry(k, len(domain.regions), record["variant"])
    if (
        json.loads(json.dumps(signals_to_json(signals))) != record["telemetry"]
        or not record["exact_return"]
    ):
        raise ValueError("telemetry or original proof mismatch")
    changes = {}
    for key, values in record["changes"].items():
        i, j = map(int, key.split("/"))
        cmds = tuple(TubeCommand.model_validate(v) for v in values)
        if (
            key != f"{i}/{j}"
            or len(cmds) != 3
            or (i, j) not in backup
            or cmds[0] != backup[i, j][0]
        ):
            raise ValueError("invalid channel or retroactive change")
        if cmds != backup[i, j]:
            changes[i, j] = cmds
    combined = [[], []]
    points = []
    for i, (r, (amp, shape, _)) in enumerate(zip(domain.regions, signals, strict=True)):
        models, basis, terminal = paths[i]
        alternatives = []
        for schedule in (backup, backup | changes):
            pair = replay(
                models,
                {j: cmd for (n, j), cmd in schedule.items() if n == i},
                steps[0].before[i],
                steps[0].commands[i],
                steps[1].commands[i],
                terminal,
                55,
            )
            if pair[0][-1] != pair[1][0] or pair[1][-1] != terminal:
                raise ValueError("broken return")
            alternatives.append(pair)
        if (
            alternatives[0][0][:56] != alternatives[1][0][:56]
            or alternatives[0][0][-1] != basis[60]
        ):
            raise ValueError("opening changed or backup mismatch")
        buses = r.network.buses
        indices = [buses.index(d.bus) for d in r.devices.resources]
        for m, step in enumerate(steps):
            no, yes = [p[m] for p in alternatives]
            check_ramps(
                no, yes, models[m], ((0, 55), (55, 60)) if not m else ((0, 60),)
            )
            trace = step.simulation[i].external
            if getattr(trace, "closing_load", None) is not None:
                raise ValueError("separate boundary requires additional audit")
            rows = []
            for t, (u, v, sample) in enumerate(
                zip(no, yes, trace.samples, strict=True)
            ):
                obs = disturbance(sample, m * 60 + t, amp, shape)
                for j, d in enumerate(r.devices.resources):
                    if (
                        d.kind in ("wind", "pv")
                        and max(u.p_mw[j], v.p_mw[j]) > obs.available_mw[j]
                    ):
                        raise ValueError("availability exceeded")
                    if (i, j) not in changes and (
                        u.p_mw[j] != v.p_mw[j] or u.q_mvar[j] != v.q_mvar[j]
                    ):
                        raise ValueError("coupled response")
                if u.storage_energy_mwh != v.storage_energy_mwh:
                    raise ValueError("storage dependency")
                if m == 0 and t == 60:
                    points.append(
                        [flow(r, s, obs.load_p_mw, obs.load_q_mvar) for s in (u, v)]
                    )
                rows.append(
                    (
                        net_box(len(buses), indices, obs.load_p_mw, u.p_mw, v.p_mw),
                        net_box(
                            len(buses), indices, obs.load_q_mvar, u.q_mvar, v.q_mvar
                        ),
                    )
                )
            combined[m].append(rows)
    masks = regional_choices(points, sorted({i for i, _ in changes}), target, record)
    proofs = [certify(domain, part) for part in combined]
    return dict(
        channels=sorted(changes),
        channel_combinations=2 ** len(changes),
        regional_delivery=masks,
        proofs=proofs,
    )


def run(prefix, holdout, limit):
    raw = prefix.read_bytes()
    data = json.loads(raw)
    saved = holdout.read_bytes()
    study = json.loads(saved)
    frozen, _, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    if (
        data["case_sha256"] != frozen.revision
        or data["economic_minutes"]
        or sha256(raw).hexdigest() != study["prefix"]
        or study["source"] != source_digest()
    ):
        raise ValueError("unmatched trial provenance")
    openings = list(range(7, data["minutes"] - 1, 30))
    if [r["minute"] for r in study["trials"]] != openings:
        raise ValueError("holdout coverage mismatch")
    if limit is not None:
        if not 1 <= limit <= len(openings):
            raise ValueError("invalid subset")
        openings = openings[:limit]
    selected = {}
    digest = sha256()
    with gzip.open(prefix.with_suffix(".snapshot.jsonl.gz"), "rb") as stream:
        for t, line in enumerate(stream):
            digest.update(line)
            if t in openings or t - 1 in openings:
                step = ClusterSafetyStep.model_validate_json(line)
                if step.minute != t or step.source != "backup":
                    raise ValueError("invalid backup")
                selected[t] = step
    if digest.hexdigest() != data["snapshot_decoded_sha256"]:
        raise ValueError("unmatched backup stream")
    results = []
    for k, trial in zip(openings, study["trials"][: len(openings)], strict=True):
        steps = selected[k], selected[k + 1]
        plan = setup(prepared.domain, k, *steps)
        fallback = {
            f"{i}/{j}": [c.model_dump(mode="json") for c in cmds]
            for (i, j), cmds in plan[2].items()
        }
        if fallback != trial["fallback"] or not np.allclose(
            plan[1], trial["target"], rtol=0, atol=1e-11
        ):
            raise ValueError("different fallback or target")
        for idx, variant, method in (
            (1, "asynchronous", "secant"),
            (4, "noisy", "linear12"),
        ):
            record = trial["records"][idx]
            if (record["variant"], record["method"]) != (variant, method):
                raise ValueError("unmatched scenario")
            try:
                result = verify(prepared.domain, steps, plan, record, k)
            except ValueError as exc:
                result = dict(unproven=str(exc))
            results.append(dict(minute=k, variant=variant, method=method, **result))
            print(
                k,
                variant,
                result.get("unproven", result.get("channel_combinations")),
                flush=True,
            )
    return dict(
        scope="independent_atomic_receipt_with_preinstalled_fallback_synthetic_load",
        scripts={
            s: sha256(Path(__file__).with_name(s + ".py").read_bytes()).hexdigest()
            for s in [*study["scripts"], Path(__file__).stem]
        },
        source=source_digest(),
        prefix=study["prefix"],
        holdout=sha256(saved).hexdigest(),
        results=results,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("prefix", "holdout", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    result = run(args.prefix, args.holdout, args.limit)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
