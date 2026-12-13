"""Recommend a reduced announced upstream rise using only information at the opening."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import numpy as np

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.resources.api import propagate_device_command
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .audit_cluster_exchange_request import read_evidence
from .common_batch_sensitivity import sensitivity
from .common_supply_exchange import mapping, merge
from .common_supply_svg import adjust, scores, simulate


def held_load_margin(domain, before, observed, published, peak):
    """Fast candidate filter under held demand and announced backup commands."""
    regions = domain.regions
    states = nominal = before
    profile = [1 + (peak - 1) * v for v in (0.0, 1 / 3, 2 / 3, 1.0, 1.0, 0.5, 0.0)]
    room = []
    scheduled = []
    for k, commands in enumerate(published):
        models = tuple(cluster_model_at(r, k) for r in regions)
        nominal = tuple(
            propagate_device_command(m, s, c)
            for m, s, c in zip(models, nominal, commands, strict=True)
        )
        old = scheduled[-1] if scheduled else before
        room.append(
            np.array(
                [
                    max(
                        0.0,
                        m.aggregate_q_ramp_mvar
                        - sum(
                            abs(x - y) for x, y in zip(a.q_mvar, b.q_mvar, strict=True)
                        )
                        - 1e-5,
                    )
                    for m, a, b in zip(models, old, nominal, strict=True)
                ]
            )
        )
        scheduled.append(nominal)
    worst = float("inf")
    for k, commands in enumerate(published):
        grid, axes = merge(domain, 0.12, profile[k + 1])
        models = tuple(cluster_model_at(r, k) for r in regions)
        candidate = adjust(
            grid,
            axes,
            regions,
            models,
            states,
            commands,
            observed,
            scheduled[k],
            profile[min(k + 2, 6)],
            sum(room[k + 1 :], np.zeros(len(regions))),
            sensitivity=sensitivity,
        )
        states = tuple(
            propagate_device_command(m, s, c)
            for m, s, c in zip(models, states, candidate, strict=True)
        )
        p = np.zeros(len(grid.buses))
        q = np.zeros_like(p)
        for (ids, _), model, obs, state, r in zip(
            axes, models, observed, states, regions, strict=True
        ):
            for j, active, reactive in zip(
                ids, obs.load_p_mw, obs.load_q_mvar, strict=True
            ):
                if active.low != active.high or reactive.low != reactive.high:
                    raise ValueError("point observations required")
                p[j] += active.low
                q[j] += reactive.low
            for d, x, y in zip(model.resources, state.p_mw, state.q_mvar, strict=True):
                j = ids[r.network.buses.index(d.bus)]
                p[j] -= x
                q[j] -= y
        margins = scores(grid, regions, axes, p, q)
        worst = min(worst, float(min(margins[: 2 * len(grid.buses)])))
        if min(margins[2 * len(grid.buses) :]) < -1e-8:
            raise ValueError("non-voltage margin")
    return worst


def propose(domain, before, observed, published, requested, reserve, resolution):
    """Bisection heuristic. No inference about feasibility of untested values."""
    if (
        len(published) != 6
        or not 1 < requested <= domain.regions[0].network.voltage_max_pu
    ):
        raise ValueError("requires a six-minute upward request")
    if not 0 < resolution <= 0.01 or not 0 <= reserve < 0.05:
        raise ValueError("invalid screening parameters")
    trials = []

    def ok(peak):
        try:
            margin = held_load_margin(domain, before, observed, published, peak)
        except ValueError as exc:
            trials.append(dict(peak=peak, reason=str(exc)))
            return False
        trials.append(dict(peak=peak, voltage_margin=margin))
        return margin >= reserve

    if ok(requested):
        return requested, trials
    if not ok(1.0):
        return None, trials
    lo, hi = 1.0, requested
    for _ in range(32):
        if hi - lo <= resolution:
            break
        mid = (lo + hi) / 2
        if ok(mid):
            lo = mid
        else:
            hi = mid
    return lo, trials


def run(report, folder, prepared, studies, revision, requested, reserve, resolution):
    info = json.loads(report.read_bytes())
    if info["source_sha256"] != source_digest() or info["revision"] != revision:
        raise ValueError("wrong source or input")
    digest = info["capture_sha256"]
    path = next(
        p
        for p in report.parent.glob("*.horizon-4.safety.json")
        if sha256(p.read_bytes()).hexdigest() == digest
    )
    ref = read_evidence(path, digest)
    first = ref.steps[0]
    started = perf_counter()
    peak, trials = propose(
        ref.domain,
        first.before,
        first.observed,
        ref.initial_continuation.commands[:6],
        requested,
        reserve,
        resolution,
    )
    elapsed = perf_counter() - started
    result = (
        {}
        if peak is None
        else simulate(ref, mapping(ref.domain, prepared, studies), peak)
    )
    result.update(
        case=revision,
        source=source_digest(),
        capture=digest,
        scope="offline_reduced_source_request_held_load_screen",
        requested=requested,
        reserve=reserve,
        resolution=resolution,
        peak=peak,
        trials=trials,
        proposal_seconds=elapsed,
        scripts={
            name: sha256(
                Path(__file__).with_name(name + ".py").read_bytes()
            ).hexdigest()
            for name in (
                "common_supply_exchange",
                "screen_tie_transfer",
                "common_supply_svg",
                "common_voltage_offer",
                "common_batch_sensitivity",
            )
        },
    )
    with (folder / f"{report.stem}-offer.json").open("x", encoding="utf8") as stream:
        json.dump(result, stream, allow_nan=False)
    print(
        report.stem,
        peak,
        elapsed,
        result.get("exact_device_return"),
        result.get("reason"),
        [
            sum(bool(r[key]["issues"]) for r in result.get("records", []))
            for key in ("baseline", "response")
        ],
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--requested", type=float, default=1.02)
    parser.add_argument("--reserve", type=float, default=0.00035)
    parser.add_argument("--resolution", type=float, default=0.0001)
    args = parser.parse_args()
    args.folder.mkdir(exist_ok=True)
    frozen, profiles, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    studies = {n: v.study for n, v in profiles.profiles}
    for report in args.reports:
        run(
            report,
            args.folder,
            prepared,
            studies,
            frozen.revision,
            args.requested,
            args.reserve,
            args.resolution,
        )
