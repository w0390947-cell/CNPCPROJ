"""Pair the same archived weather input with local caps, including rejected cases."""

import argparse
import json
import os
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from time import perf_counter
import numpy as np

from .baseline import HERE, save, catalog
from .bounds import checked
from .schedule import split
from .seasons import WEATHER, SEED, profile, folder
from .trial import run, score


def necessary(op, identity, g, data):
    """Lossless necessary ratings under arbitrary control. Round the requirement down."""
    step = op.sampling.step_seconds
    load = data["load"][:, g.buses].sum(1)
    renewable = data["available"][:, g.renewables].sum(1)
    net = load - renewable
    batteries = [op.rows[i] for i in g.batteries]
    rating = op.network.branches[g.root].rating_mva
    power = sum(b.power_mw for b in batteries)
    total = sum((b.capacity_mwh - b.minimum_mwh) * b.eta_discharge for b in batteries)
    opening = sum((b.initial_mwh - b.minimum_mwh) * b.eta_discharge for b in batteries)
    closing = sum((b.capacity_mwh - b.initial_mwh) * b.eta_discharge for b in batteries)
    # No more than this net discharge is available within each interval.
    # First and last minute endpoints have known inventory. Allow for rectangular
    # sample integration versus each linear actuator transition over the interval.
    prefix = np.r_[0, np.cumsum(net.reshape(1440, -1).mean(1)) / 60]
    reserve = step * power / 3600 + 1e-7
    requirement = -np.inf
    for end in range(1, 1441):
        credit = np.full(end, total if end != 1440 else closing, dtype=float)
        credit[0] = opening if end != 1440 else 0.0
        start = np.arange(end)
        req = (prefix[end] - prefix[start] - credit - reserve) * 60 / (end - start)
        k = int(np.argmax(req))
        if req[k] > requirement:
            requirement = float(req[k])
            worst = (k, end)
    point = int(np.argmax(net))
    min_point = net[point] - power - 1e-8
    return dict(
        line=identity.branch_ids[g.root],
        rating_mva=rating,
        peak_net_mw=net[point],
        peak_second=point * step,
        discharge_limit_mw=power,
        required_point_mw=min_point,
        required_interval_mw=requirement,
        critical_minutes=worst,
        day_net_mwh=prefix[-1],
        minimum_shortfall_mw=max(0.0, max(min_point, requirement) - rating),
    )


def paired(job):
    day, step, row = job
    name = row["name"]
    out = folder(day, step)
    raw = json.loads((out / f"{name}-ref.json").read_bytes())
    if any(raw[k] != v for k, v in row.items()):
        raise ValueError("wrong weather baseline")
    model = profile(name, day, step)
    op, _, identity = model
    study = (out / f"{name}-study.json").read_bytes()
    if sha256(study).hexdigest() != row["study_sha256"] or json.loads(
        study
    ) != op.study.model_dump(mode="json"):
        raise ValueError("profile changed")
    data = checked(out, row)
    checks = [necessary(op, identity, g, data) for g in split(op)]
    result = dict(
        name=name,
        feeders=checks,
        reference_mwh=row["purchased_mwh"],
        reference_cost=row["cost_cny"],
        floor_mwh=row["floor_mwh"],
    )
    if any(c["minimum_shortfall_mw"] > 0 for c in checks):
        result["failure"] = "insufficient_feeder_rating_even_lossless"
        return result, None
    try:
        trial, pq = run(
            (row, SEED, "nativecap", 0, 1440, step, 0.025, 6),
            custom=(out, model),
            bill_ratio=1.15 if day.endswith("16") else None,
        )
    except (ValueError, ArithmeticError) as error:
        result["failure"] = str(error)
        return result, None
    result["trial"] = trial
    return result, pq


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--step", type=int, choices=(1, 10), default=10)
    parser.add_argument(
        "--days", nargs="+", choices=list(WEATHER), default=list(WEATHER)
    )
    parser.add_argument("--workers", type=int, default=4)
    a = parser.parse_args()
    limits = catalog().cluster_limits
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for day in a.days:
            start = perf_counter()
            base = json.loads((HERE / f"season-{day}-{a.step}s.json").read_bytes())
            if (
                base["weather_sha256"] != WEATHER[day]["sha256"]
                or base["step_seconds"] != a.step
                or base["day"] != day
                or [r["name"] for r in base["regions"]]
                != list(catalog().network.members)
            ):
                raise ValueError("unpaired cases")
            rows = list(
                pool.map(paired, [(day, a.step, row) for row in base["regions"]])
            )
            report = dict(
                day=day,
                step_seconds=a.step,
                bill_ratio=1.15 if day.endswith("16") else None,
                scope="weather_sensitivity_only",
                baseline_mwh=base["baseline_mwh"],
                baseline_cost=base["baseline_cost"],
                upper_pct=base["upper_pct"],
                regions=[r for r, _ in rows],
                wall_seconds=perf_counter() - start,
            )
            if all(pq is not None for _, pq in rows):
                total = sum(r["trial"]["candidate_mwh"] for r, _ in rows)
                if total < base["floor_mwh"] - 1e-6:
                    raise ArithmeticError("relaxation mismatch")
                report.update(
                    candidate_mwh=total,
                    candidate_cost=sum(r["trial"]["candidate_cost"] for r, _ in rows),
                    reduction_pct=100 * (1 - total / base["baseline_mwh"]),
                    joint=score(
                        sum(pq for _, pq in rows),
                        limits.import_limit_mw,
                        limits.min_power_factor,
                    ),
                )
            save(HERE / f"paired-{day}-{a.step}s.json", report)
            print(
                day,
                {k: v for k, v in report.items() if k not in ("regions", "joint")},
                [(r["name"], r.get("failure")) for r, _ in rows if "failure" in r],
                flush=True,
            )


if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    main()
