"""Hold out equally spaced backup windows; test subminute load correction and noisy telemetry."""

import argparse
import gzip
import json
from hashlib import sha256
from pathlib import Path

import numpy as np
from scipy.signal import savgol_coeffs

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyStep
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .audit_late_exchange import certify, enclosed
from .backtest_exchange_prediction import flow
from .continuous_supply import exact_net
from .late_exchange_correction import disturbance, opening, prepare, replay, revise


def coefficients(method):
    if method == "secant":
        return np.array([-1.4, 0, 0, 0, 0, 2.4])
    size = {"linear": 6, "linear12": 12, "linear24": 24}.get(method)
    if size:
        return savgol_coeffs(size, 1, pos=size - 1, use="dot") + 7 * savgol_coeffs(
            size, 1, deriv=1, pos=size - 1, use="dot"
        )
    raise ValueError("unknown filter")


def history(samples, scale, method):
    weights = coefficients(method)
    if len(samples) != len(weights) or len(scale) != len(weights):
        raise ValueError("wrong number of completed measurements")
    return tuple(
        weights @ (np.asarray([getattr(v, axis) for v in samples]) * scale[:, None])
        for axis in ("load_p_mw", "load_q_mvar")
    )


def setup(domain, k, first, second):
    paths = [
        opening(r, k, (s, c), d)
        for r, s, c, d in zip(
            domain.regions, first.before, first.commands, second.commands, strict=True
        )
    ]
    target = np.zeros(2)
    for i, (r, (_, basis, terminal)) in enumerate(
        zip(domain.regions, paths, strict=True)
    ):
        if (
            basis[60] != first.after[i]
            or terminal != second.after[i]
            or first.after[i] != second.before[i]
        ):
            raise ValueError("not a continuous unaltered backup path")
        obs = first.observed[i]
        target += flow(
            r,
            basis[60],
            [x.low for x in obs.load_p_mw],
            [x.low for x in obs.load_q_mvar],
        )
    return paths, target, prepare(paths, 55)


def simulate(domain, k, steps, plan, variant, method):
    paths, target, fallback = plan
    signals = telemetry(k, len(domain.regions), variant)
    size = len(coefficients(method))
    forecasts = []
    for trace, (amp, shape, scale) in zip(steps[0].simulation, signals, strict=True):
        samples = [
            disturbance(trace.external.samples[j], j, amp, shape)
            for j in range(54 - size, 54)
        ]
        forecasts.append(history(samples, scale[-size:], method))
    return evaluate(domain, steps, paths, target, fallback, signals, forecasts)


def telemetry(k, count, variant):
    rng = np.random.default_rng([20261212, k])
    signals = []
    for i in range(count):
        start = int(rng.integers(16, 51))
        top = int(rng.integers(max(44, start + 5), 75))
        stop = int(rng.integers(max(top + 8, 84), 117))
        fraction = float(rng.uniform(-0.0015, 0.0015)) if variant != "native" else 0.0
        noise = (
            np.random.default_rng([20261212, k, i, 1]).normal(0, 0.00025, 24)
            if variant == "noisy"
            else np.zeros(24)
        )
        signals.append((fraction, (start, top, stop), 1 + noise))
    return signals


def evaluate(domain, steps, paths, target, fallback, signals, forecasts):
    edits, estimate = revise(domain.regions, paths, forecasts, target, fallback, 55)
    if any(v[0] != fallback[idx][0] for idx, v in edits.items()):
        raise ValueError("retroactive change")
    totals = [np.zeros(2), np.zeros(2)]
    combined = [[], []]
    for i, (r, (amp, shape, _)) in enumerate(zip(domain.regions, signals, strict=True)):
        jobs = {
            j: cmd for (region, j), cmd in (fallback | edits).items() if region == i
        }
        sequences = replay(
            paths[i][0],
            jobs,
            steps[0].before[i],
            steps[0].commands[i],
            steps[1].commands[i],
            paths[i][2],
            55,
        )
        for m, (step, states) in enumerate(zip(steps, sequences, strict=True)):
            rows = []
            for t, (s, sample) in enumerate(
                zip(states, step.simulation[i].external.samples, strict=True)
            ):
                v = disturbance(sample, m * 60 + t, amp, shape)
                if any(
                    d.kind in ("pv", "wind") and s.p_mw[j] > v.available_mw[j]
                    for j, d in enumerate(r.devices.resources)
                ):
                    raise ValueError("renewable availability exceeded")
                if m == 0 and t == 60:
                    for idx, device in enumerate((paths[i][1][60], s)):
                        totals[idx] += flow(r, device, v.load_p_mw, v.load_q_mvar)
                rows.append(tuple(enclosed(axis) for axis in exact_net(r, v, s)))
            combined[m].append(rows)
    proofs = [certify(domain, part) for part in combined]
    return dict(
        original=(totals[0] - target).tolist(),
        revised=(totals[1] - target).tolist(),
        predicted=estimate.tolist(),
        exact_return=True,
        proofs=proofs,
        changes={
            f"{i}/{j}": [c.model_dump(mode="json") for c in cmds]
            for (i, j), cmds in edits.items()
        },
        telemetry=signals_to_json(signals),
    )


def signals_to_json(signals):
    return [[amp, shape, noise.tolist()] for amp, shape, noise in signals]


def run(prefix, reference):
    raw = prefix.read_bytes()
    data = json.loads(raw)
    frozen, _, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    if frozen.revision != data["case_sha256"] or data["economic_minutes"]:
        raise ValueError("requires matched all-backup prefix")
    opening_minutes = set(range(7, data["minutes"] - 1, 30))
    selected = {}
    digests = [sha256(), sha256()]
    with (
        gzip.open(prefix.with_suffix(".snapshot.jsonl.gz"), "rb") as current,
        gzip.open(reference, "rb") as baseline,
    ):
        for i in range(data["minutes"]):
            lines = current.readline(), baseline.readline()
            for h, line in zip(digests, lines, strict=True):
                h.update(line)
            if i in opening_minutes or i - 1 in opening_minutes:
                a, b = map(ClusterSafetyStep.model_validate_json, lines)
                if (
                    a.minute != i
                    or b.minute != i
                    or a.source != "backup"
                    or a.commands != b.commands
                    or a.before != b.before
                    or a.after != b.after
                ):
                    raise ValueError("different matched window")
                selected[i] = a
        if current.read(1) or [h.hexdigest() for h in digests] != [
            data["snapshot_decoded_sha256"],
            data["reference_decoded_sha256"],
        ]:
            raise ValueError("digest mismatch")
    trials = []
    for k in sorted(opening_minutes):
        steps = (selected[k], selected[k + 1])
        plan = setup(prepared.domain, k, *steps)
        fallback = {
            f"{i}/{j}": [c.model_dump(mode="json") for c in cmds]
            for (i, j), cmds in plan[2].items()
        }
        records = []
        for variant, method in (
            ("native", "secant"),
            ("asynchronous", "secant"),
            ("noisy", "secant"),
            ("noisy", "linear"),
            ("noisy", "linear12"),
            ("noisy", "linear24"),
        ):
            try:
                record = simulate(prepared.domain, k, steps, plan, variant, method)
            except ValueError as exc:
                record = dict(rejected=str(exc))
            records.append(dict(variant=variant, method=method, **record))
        trials.append(
            dict(minute=k, target=plan[1].tolist(), fallback=fallback, records=records)
        )
        print(k, [r.get("rejected", r.get("revised")) for r in records], flush=True)
    return dict(
        scope="paired_opening_holdouts_synthetic_absolute_target_no_field_order",
        source=source_digest(),
        prefix=sha256(raw).hexdigest(),
        scripts={
            s: sha256(Path(__file__).with_name(s + ".py").read_bytes()).hexdigest()
            for s in (
                "holdout_late_exchange",
                "late_exchange_correction",
                "audit_late_exchange",
                "continuous_supply",
                "backtest_exchange_prediction",
            )
        },
        trials=trials,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("prefix", "reference", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    result = run(args.prefix, args.reference)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
