"""Causal one-minute load-increment forecasts for absolute exchange tracking."""

import argparse
import json
from hashlib import sha256
from math import fsum
from pathlib import Path

import numpy as np

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case


def aggregate(observed):
    result = []
    for region in observed:
        for axis in (region.load_p_mw, region.load_q_mvar):
            if any(v.low != v.high for v in axis):
                raise ValueError("only measured point loads are valid")
        result.append(
            [
                fsum(v.low for v in axis)
                for axis in (region.load_p_mw, region.load_q_mvar)
            ]
        )
    return np.array(result)


def predict(history, window=60):
    """Separate P and Q autoregressions, trained exclusively on completed differences."""
    history = np.asarray(history)
    if (
        history.ndim != 3
        or history.shape[-1] != 2
        or len(history) == 0
        or not np.isfinite(history).all()
    ):
        raise ValueError("require a finite chronological region-by-PQ history")
    changes = np.diff(history[-(window + 3) :], axis=0)
    if len(changes) < 15:
        return np.zeros_like(history[-1])
    result = np.zeros_like(history[-1], dtype=float)
    for axis in np.ndindex(result.shape):
        delta = changes[(slice(None), *axis)]
        lagged = np.column_stack((np.ones(len(delta) - 2), delta[1:-1], delta[:-2]))
        coefficients = np.linalg.lstsq(lagged, delta[2:], rcond=None)[0]
        estimate = coefficients @ [1.0, delta[-1], delta[-2]]
        result[axis] = np.clip(estimate, min(delta.min(), 0.0), max(delta.max(), 0.0))
    return result


def summarize(error):
    magnitude = np.abs(error)
    return dict(
        mae=magnitude.mean(axis=0).tolist(),
        p95=np.quantile(magnitude, 0.95, axis=0).tolist(),
        max=magnitude.max(axis=0).tolist(),
        bias=error.mean(axis=0).tolist(),
    )


def evaluate(values):
    count = len(values)
    totals = values.sum(axis=1)
    observed = np.diff(totals, axis=0)
    predictions = {"hold": np.zeros_like(observed)}
    for lag in (1, 5, 15):
        forecast = np.zeros_like(observed)
        forecast[lag:] = (totals[lag:-1] - totals[: -lag - 1]) / lag
        predictions[f"trend_{lag}"] = forecast
    for window in (60, 180):
        predictions[f"regional_ar2_{window}"] = np.asarray(
            [
                predict(values[max(0, k - window - 2) : k + 1], window).sum(axis=0)
                for k in range(count - 1)
            ]
        )
    results = {}
    for name, predicted in predictions.items():
        error = predicted - observed
        results[name] = dict(
            all=summarize(error),
            blocks=[summarize(block) for block in np.array_split(error, 4)],
            windows={
                str(k): error[k].tolist()
                for k in (360, 690, 750, 1080)
                if k < len(error)
            },
        )
    return results


def run(output):
    frozen, _, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    values = np.array(
        [
            aggregate(prepared.observe(k))
            for k in range(len(prepared.domain.regions[0].forecasts))
        ]
    )
    results = evaluate(values)
    for key, data in results.items():
        print(key, data["all"]["mae"], data["all"]["p95"], flush=True)
    record = dict(
        scope="synchronized_measured_load_differences_excluding_losses_and_generation",
        regions=[r.region for r in prepared.domain.regions],
        case=frozen.revision,
        source=source_digest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        samples=len(values),
        units=["MW", "Mvar"],
        results=results,
        loads=values.tolist(),
    )
    with output.open("x", encoding="utf8") as stream:
        json.dump(record, stream, ensure_ascii=False, allow_nan=False, indent=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
