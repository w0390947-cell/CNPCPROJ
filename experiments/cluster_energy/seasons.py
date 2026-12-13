"""Four independent whole-day weather sensitivities on the six-area current-rule case."""

import argparse
import json
import os
from hashlib import sha256
from concurrent.futures import ProcessPoolExecutor
from time import perf_counter

from oilfield_energy.bootstrap.adapters.local_operation import prepare_local_region
from oilfield_energy.workflows.research_case.contracts_hour import FrozenFleetRun
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from tools.screen_yanan_economic_headroom import solve_slot_relaxation
from .baseline import OUT, HERE, PIN, ROOT, setup, catalog, save, run_region
from .bounds import checked

WEATHER = json.loads((HERE / "weather.json").read_bytes())
SEED = 20261110


def profile(name, day, step):
    source = setup(name, SEED)[0]
    frozen = FrozenFleetRun.model_validate_json(
        (ROOT / name / "frozen-input.json").read_bytes()
    )
    region = frozen.case.network.regions[0]
    weather = WEATHER[day]
    spec = source.study.model_dump(mode="json")
    spec["start"] = weather["start"]
    rated = {d.resource_id: d.p.high for d in source.devices}
    for kind in ("wind", "pv"):
        for g in spec[kind]:
            g["available_mw"] = [rated[g["id"]] * v for v in weather[kind]]
    spec["assumptions"]["weather_sensitivity"] = (
        f"POWER {day}, same synthetic loads and tariff, not telemetry"
    )
    study = type(source.study).model_validate(spec)
    revision = sha256(study.model_dump_json().encode()).hexdigest()
    model = prepare_local_region(
        FleetProfile(study, region, revision),
        name.upper(),
        source.sampling.model_copy(update={"step_seconds": step}),
        cluster=True,
    )
    op = model[0]
    if (
        op.network != source.network
        or op.devices != source.devices
        or op.study.local_rules != source.study.local_rules
        or op.study.storage != source.study.storage
        or op.study.p_load_mw != source.study.p_load_mw
        or op.study.q_load_mvar != source.study.q_load_mvar
    ):
        raise ValueError("non-weather conditions changed")
    return model


def folder(day, step):
    return OUT / f"weather-{day}-{step}s"


def baseline(job):
    day, step, name = job
    out = folder(day, step)
    out.mkdir(parents=True, exist_ok=True)
    model = profile(name, day, step)
    op = model[0]
    save(out / f"{name}-study.json", op.study.model_dump(mode="json"))
    row = run_region((name, SEED, 1440, out), custom=model)
    data = checked(out, row)
    demand = data["load"].sum(1).reshape(96, -1).mean(1)
    gen = (
        data["available"][:, list(op.wind) + list(op.pv)].sum(1).reshape(96, -1).mean(1)
    )
    floor = solve_slot_relaxation(
        op.study,
        demand,
        gen,
        sample_seconds=step,
        terminal_mwh=row["terminal"],
        minimize_cost=False,
        relax_storage_sampling=True,
        slot_minutes=15,
    )
    row.update(
        floor_mwh=floor,
        demand_mwh=demand.sum() / 4,
        available_mwh=gen.sum() / 4,
        export_samples=int((data["pq"][:, 0] < -1e-8).sum()),
        study_sha256=sha256((out / f"{name}-study.json").read_bytes()).hexdigest(),
    )
    save(out / f"{name}-ref.json", row)
    print(day, name, row["purchased_mwh"], floor, flush=True)
    return row


def summarize(day, step, rows):
    exports = sum(r["export_samples"] for r in rows)
    ref = sum(r["purchased_mwh"] for r in rows)
    floor = sum(r["floor_mwh"] for r in rows)
    upper = 100 * (1 - floor / ref)
    info = dict(
        day=day,
        step_seconds=step,
        scope="weather_sensitivity_only",
        seed=SEED,
        parent=PIN,
        weather_sha256=WEATHER[day]["sha256"],
        baseline_mwh=ref,
        baseline_cost=sum(r["cost_cny"] for r in rows),
        floor_mwh=floor,
        upper_pct=upper,
        baseline_export_samples=exports,
        regions=[
            {k: v for k, v in r.items() if k not in ("network", "branches")}
            for r in rows
        ],
    )
    save(HERE / f"season-{day}-{step}s.json", info)
    print(day, ref, floor, upper, exports, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--step", type=int, choices=(1, 10), default=10)
    parser.add_argument(
        "--days", nargs="+", choices=list(WEATHER), default=list(WEATHER)
    )
    parser.add_argument("--workers", type=int, default=4)
    a = parser.parse_args()
    start = perf_counter()
    names = list(catalog().network.members)
    jobs = [(day, a.step, name) for day in a.days for name in names]
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        results = pool.map(baseline, jobs)
        for day in a.days:
            rows = [next(results) for _ in names]
            summarize(day, a.step, rows)
    print("wall", perf_counter() - start)


if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    main()
