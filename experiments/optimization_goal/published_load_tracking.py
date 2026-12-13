"""Causal region-level correction of next-minute published forecasts."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

import numpy as np
from scipy.linalg import solve

from .cluster_load_tracking import summarize


def fit(history, published, *, window=60, penalty=0.05):
    """Only the final issued forecast may extend past the last measurement."""
    actual = np.asarray(history, dtype=float)
    expected = np.asarray(published, dtype=float)
    if (
        actual.ndim != 3
        or actual.shape[-1] != 2
        or not len(actual)
        or not actual.shape[1]
        or expected.shape != (len(actual) + 1, *actual.shape[1:])
        or not np.isfinite(actual).all()
        or not np.isfinite(expected).all()
        or not np.isfinite(penalty)
        or penalty <= 0
        or window < 12
    ):
        raise ValueError("invalid issued forecast or observed history")
    actual = actual[-window - 3 :]
    expected = expected[-len(actual) - 1 :]
    changes = np.diff(actual, axis=0)
    if len(changes) < 14:
        return np.zeros_like(actual[-1])
    issued = np.diff(expected, axis=0)
    residual = actual - expected[:-1]
    features = np.stack([issued[2:], residual[2:], changes[1:], changes[:-1]], axis=-1)
    out = np.zeros_like(actual[-1])
    for r, k in np.ndindex(out.shape):
        history_x = features[:-1, r, k]
        center = history_x.mean(axis=0)
        scale = history_x.std(axis=0)
        target = changes[2:, r, k]
        width = target.std()
        # Suppress nearly constant axes and cap extrapolation beyond the training range.
        keep = scale > np.maximum(1e-10, 1e-5 * width)
        delta = target.mean()
        if np.any(keep) and width > 0:
            z = (features[:, r, k, keep] - center[keep]) / scale[keep]
            matrix = z[:-1].T @ z[:-1] + penalty * len(target) * np.eye(sum(keep))
            beta = solve(matrix, z[:-1].T @ (target - delta), assume_a="pos")
            delta += np.clip(z[-1], -4, 4) @ beta
        out[r, k] = np.clip(delta, min(0, target.min()), max(0, target.max()))
    return out


def evaluate(y, f):
    truth = np.diff(y, axis=0).sum(axis=1)
    estimated = np.asarray(
        [
            fit(y[max(0, i - 62) : i + 1], f[max(0, i - 62) : i + 2]).sum(axis=0)
            for i in range(len(truth))
        ]
    )
    predicted = {
        "hold": np.zeros_like(truth),
        "published_change": np.diff(f, axis=0).sum(axis=1),
        "regional_ridge": estimated,
    }
    report = {}
    for key, p in predicted.items():
        error = p - truth
        report[key] = dict(
            all=summarize(error),
            segments=[summarize(x) for x in np.array_split(error, 4)],
            tail_surprises=np.count_nonzero(
                np.abs(error) > np.quantile(np.abs(truth), 0.95, axis=0), axis=0
            ).tolist(),
        )
    return report


def scenarios(y, f):
    yield "original", y, f
    scale = np.maximum(np.std(np.diff(y, axis=0), axis=0), 1e-8)
    rng = np.random.default_rng(20261212)
    yield "measurement_noise", y + rng.standard_normal(size=y.shape) * scale * 0.25, f
    shift = np.ones_like(y)
    shift[len(y) // 3 : len(y) // 2, ::2, :] *= 1.1
    shift[2 * len(y) // 3 :, 1::2, :] *= 0.92
    yield "unannounced_levels", y * shift, f
    yield "stale_schedule", y, np.vstack([np.repeat(f[:1], 15, axis=0), f[:-15]])
    yield "delayed_demand", np.vstack([np.repeat(y[:1], 5, axis=0), y[:-5]]), f


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("observations", "issued", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    raw, raw_f = args.observations.read_bytes(), args.issued.read_bytes()
    observations, issued = json.loads(raw), json.loads(raw_f)
    if issued["observation_sha256"] != sha256(raw).hexdigest():
        raise ValueError("unmatched history")
    y = np.asarray(observations["loads"])
    f = np.asarray(issued["forecast"])
    if y.shape != f.shape or len(y) < 60:
        raise ValueError("incomplete axes")
    results = {}
    for key, actual, forecast in scenarios(y, f):
        results[key] = evaluate(actual, forecast)
        print(key, results[key]["regional_ridge"]["all"], flush=True)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(
            dict(
                scope="load_only_original_and_synthetic_sensitivity",
                script=sha256(Path(__file__).read_bytes()).hexdigest(),
                issued_sha256=sha256(raw_f).hexdigest(),
                inputs=issued["observation_sha256"],
                results=results,
            ),
            stream,
            indent=2,
            allow_nan=False,
        )


if __name__ == "__main__":
    main()
