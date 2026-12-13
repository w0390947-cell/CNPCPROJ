"""Rolling one-minute exchange prediction on an already matched, all-backup prefix."""

import argparse
import gzip
import json
from hashlib import sha256
from pathlib import Path

import numpy as np

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.resources.api import propagate_device_command
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyStep
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .cluster_load_tracking import aggregate, summarize
from .issued_load_schedule import expected_load
from .published_load_tracking import fit


def flow(region, state, p, q):
    active = list(p)
    reactive = list(q)
    for r, x, y in zip(region.devices.resources, state.p_mw, state.q_mvar, strict=True):
        idx = region.network.buses.index(r.bus)
        active[idx] -= x
        reactive[idx] -= y
    row = radial_point_observation(region.network, tuple(active), tuple(reactive))
    return np.array([row.pcc_p_mw, row.pcc_q_mvar])


def distribute(axis, delta):
    weights = np.abs(axis)
    if not weights.sum():
        if delta:
            raise ValueError("no measured support for demand correction")
        return axis
    return np.asarray(axis) + delta * (weights / weights.sum())


def predict(domain, k, before, observed, commands, changes):
    predictions = {name: np.zeros(2) for name in changes}
    for i, (r, state, obs, cmd) in enumerate(
        zip(domain.regions, before, observed, commands, strict=True)
    ):
        endpoint = propagate_device_command(cluster_model_at(r, k), state, cmd)
        p = [x.low for x in obs.load_p_mw]
        q = [x.low for x in obs.load_q_mvar]
        for name, delta in changes.items():
            predictions[name] += flow(
                r, endpoint, distribute(p, delta[i, 0]), distribute(q, delta[i, 1])
            )
    return predictions


def actual(domain, step):
    truth = np.zeros(2)
    for r, s, t in zip(domain.regions, step.after, step.simulation, strict=True):
        sample = t.external.samples[-1]
        if t.device.samples[-1].state != s or len(t.external.samples) != 61:
            raise ValueError("unexpected trace")
        truth += flow(r, s, sample.load_p_mw, sample.load_q_mvar)
    return truth


def rolling_errors(errors, window=60):
    """Past-only empirical rectangle, without assuming independent measurements."""
    abs_error = np.abs(errors)
    bounds = np.array(
        [
            np.quantile(abs_error[k - window : k], 0.975, axis=0, method="higher")
            for k in range(window, len(errors))
        ]
    )
    return dict(
        all=summarize(errors),
        quarters=[summarize(b) for b in np.array_split(errors, 4)],
        calibrated=len(bounds),
        median_halfwidth=np.median(bounds, axis=0).tolist(),
        covered=int(np.all(abs_error[window:] <= bounds, axis=1).sum()),
        within_two_milli=int(np.all(abs_error <= 0.002, axis=1).sum()),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("prefix", "issued", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    raw = args.prefix.read_bytes()
    schedule = args.issued.read_bytes()
    info = json.loads(raw)
    issued = json.loads(schedule)
    frozen, _, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    if (
        info["scope"]
        != "matched_open_prefix_metering_not_full_day_or_independent_controller_replay"
        or info["economic_minutes"]
        or info["minutes"] <= 60
        or info["source_sha256"] != source_digest()
        or not info["case_sha256"] == issued["case"] == frozen.revision
        or issued["scope"] != "nominal_openings_with_published_linear_interpolation"
    ):
        raise ValueError("not a matched backup prefix")
    history = []
    forecasts = np.asarray(issued["forecast"])
    digest = sha256()
    records = []
    with gzip.open(args.prefix.with_suffix(".snapshot.jsonl.gz"), "rb") as stream:
        for k in range(info["minutes"]):
            line = stream.readline()
            digest.update(line)
            step = ClusterSafetyStep.model_validate_json(line)
            if (
                step.minute != k
                or step.source != "backup"
                or expected_load(prepared.ports, k + 1) != issued["forecast"][k + 1]
            ):
                raise ValueError("unexpected time or schedule")
            now = aggregate(step.observed)
            history.append(now)
            changes = {
                "hold": np.zeros_like(now),
                "issued": forecasts[k + 1] - now,
                "ridge": fit(history[-63:], forecasts[max(0, k - 62) : k + 2]),
            }
            predicted = predict(
                prepared.domain, k, step.before, step.observed, step.commands, changes
            )
            realized = actual(prepared.domain, step)
            records.append(
                dict(
                    minute=k,
                    actual=realized.tolist(),
                    errors={
                        key: (value - realized).tolist()
                        for key, value in predicted.items()
                    },
                )
            )
            if (k + 1) % 60 == 0:
                print(k + 1, flush=True)
        if stream.read(1) or digest.hexdigest() != info["snapshot_decoded_sha256"]:
            raise ValueError("prefix differs")
    results = {
        name: rolling_errors(np.asarray([r["errors"][name] for r in records]))
        for name in records[0]["errors"]
    }
    with args.output.open("x", encoding="utf8") as out:
        json.dump(
            dict(
                scope="offline_backup_endpoint_at_60s_not_request_execution",
                prefix=sha256(raw).hexdigest(),
                schedule=sha256(schedule).hexdigest(),
                source=source_digest(),
                results=results,
                records=records,
                scripts={
                    s: sha256(
                        Path(__file__).with_name(s + ".py").read_bytes()
                    ).hexdigest()
                    for s in (
                        "backtest_exchange_prediction",
                        "issued_load_schedule",
                        "published_load_tracking",
                        "cluster_load_tracking",
                    )
                },
            ),
            out,
            allow_nan=False,
            indent=2,
        )


if __name__ == "__main__":
    main()
