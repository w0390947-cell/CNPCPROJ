"""Paired cost-guard alternatives. Include non-storage members and failed trials."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from time import perf_counter

from .baseline import HERE, OUT, catalog, setup, save
from .seasons import SEED, profile, folder
from .trial import run, score


def member(job):
    day, step, row, ratios = job
    name = row["name"]
    if day == "original":
        model = setup(name, SEED)
        out = OUT / f"{SEED}-1440"
    else:
        model = profile(name, day, step)
        out = folder(day, step)
        if model[0].study.model_dump(mode="json") != json.loads(
            (out / f"{name}-study.json").read_bytes()
        ):
            raise ValueError("input changed")
    results = {}
    for ratio in ratios:
        try:
            results[ratio] = run(
                (row, SEED, "nativecap", 0, 1440, step, 0.025, 6),
                custom=(out, model),
                bill_ratio=ratio,
            )
        except (ArithmeticError, ValueError) as error:
            results[ratio] = (dict(name=name, failure=str(error)), None)
        if not model[0].storage:
            return {r: results[ratio] for r in ratios}
    return results


def evaluate(day, step, ratios, workers):
    start = perf_counter()
    if day == "original" and step != 1:
        raise ValueError("original full-day run uses 1 second")
    file = (
        OUT / f"{SEED}-1440/baseline.json"
        if day == "original"
        else HERE / f"season-{day}-{step}s.json"
    )
    base = json.loads(file.read_bytes())
    limits = catalog().cluster_limits
    if [r["name"] for r in base["regions"]] != list(catalog().network.members):
        raise ValueError("incomplete input")
    with ProcessPoolExecutor(max_workers=workers) as pool:
        allrows = list(
            pool.map(member, [(day, step, row, ratios) for row in base["regions"]])
        )
    for ratio in ratios:
        rows = [r[ratio][0] for r in allrows]
        result = dict(
            day=day,
            step=step,
            ratio=ratio,
            scope="research_only",
            regions=rows,
            batch_wall_seconds=perf_counter() - start,
            batch_ratios=ratios,
        )
        if all("failure" not in r for r in rows):
            summary = {
                k: sum(r[k] for r in rows)
                for k in (
                    "original_mwh",
                    "candidate_mwh",
                    "original_cost",
                    "candidate_cost",
                )
            }
            summary.update(
                reduction_pct=100
                * (1 - summary["candidate_mwh"] / summary["original_mwh"]),
                saved_cny=summary["original_cost"] - summary["candidate_cost"],
                joint=score(
                    sum(r[ratio][1] for r in allrows),
                    limits.import_limit_mw,
                    limits.min_power_factor,
                ),
            )
            result["summary"] = summary
            print(ratio, summary, flush=True)
        else:
            print(ratio, [r for r in rows if "failure" in r], flush=True)
        save(HERE / f"bill-{day}-{step}s-{ratio}.json", result)


if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    parser = argparse.ArgumentParser()
    parser.add_argument("--step", type=int, choices=(1, 10), default=10)
    parser.add_argument("--day", choices=("original", "20240715"), default="20240715")
    parser.add_argument("--ratios", type=float, nargs="+", default=[0.75, 1.0, 1.1])
    parser.add_argument("--workers", type=int, default=3)
    a = parser.parse_args()
    evaluate(a.day, a.step, a.ratios, a.workers)
