"""Re-run the pinned local controllers with the cluster's regional noise and clocks."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path

import numpy as np

from oilfield_energy.bootstrap.adapters.local_operation import prepare_local_region
from oilfield_energy.bootstrap.adapters.research_catalog import freeze_network
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.research_case.contracts_hour import FrozenFleetRun
from oilfield_energy.workflows.research_case.contracts_inventory import (
    NetworkResearchCase,
)
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile

ROOT = Path("archives/runs/yanan-single-current/20261203T175546Z")
OUT = Path("artifacts/cluster-energy")
HERE = Path(__file__).parent
PIN = "dfe1f4c1b37a379ef651ad9bbe1828063940d629bbf9b5def0764b1697facd76"


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".writing")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8"
    )
    tmp.replace(path)


def catalog():
    with sqlite3.connect(
        "file:artifacts/research-versions/cases.sqlite3?mode=ro", uri=True
    ) as db:
        raw = db.execute(
            "SELECT payload FROM cases WHERE input_sha256=?", (PIN,)
        ).fetchone()
        if not raw:
            raw = db.execute(
                "SELECT payload FROM network_case_archive WHERE input_sha256=?", (PIN,)
            ).fetchone()
    if raw is None:
        raise ValueError("Pinned current-control cluster required")
    case = NetworkResearchCase.model_validate_json(raw[0])
    if (
        freeze_network(case)[0] != PIN
        or case.execution_events
        or case.device_command_events
    ):
        raise ValueError("Unexpected cluster input")
    return case


def setup(name, seed):
    base = ROOT / name
    frozen = FrozenFleetRun.model_validate_json(
        (base / "frozen-input.json").read_bytes()
    )
    pins = {m.input_sha256 for m in catalog().member_cases}
    case = frozen.case
    if freeze_network(case)[0] != frozen.revision or frozen.revision not in pins:
        raise ValueError("Member is not part of pinned comparison")
    region = case.network.regions[0]
    request = json.loads((base / "result.json").read_bytes())["request"]
    if (
        region.id != name
        or not case.fleet_profile.local_rules
        or request.get("events")
        or request["sample_step_seconds"] != 1
        or case.execution_events
        or case.storage_energy_events
    ):
        raise ValueError("Unsupported comparison")
    policy = SecondInputPolicy(
        step_seconds=1, **{**request["disturbance"], "seed": seed}
    )
    profile = FleetProfile(case.fleet_profile, region, frozen.revision)
    return prepare_local_region(profile, name.upper(), policy, cluster=True)


def run_region(job, custom=None):
    name, seed, minutes, out = job
    start = time.perf_counter()
    op, domain, identity = setup(name, seed) if custom is None else custom
    n = len(op.network.buses)
    d = len(op.devices)
    count = 60 // op.sampling.step_seconds
    x = np.empty((minutes * count, 2 * n + d))
    pq = np.empty((minutes * count, 2))
    history = []
    # Observe the native inputs passed into minute() without drawing a second disturbance.
    original = op.external

    def captured(k):
        cycle = original(k)
        x[count * k : count * (k + 1)] = [
            s.load_p_mw + s.load_q_mvar + s.available_mw for s in cycle.samples[:-1]
        ]
        return cycle

    op.external = captured
    for k in range(minutes):
        row, p, q = op.minute(k)
        pq[count * k : count * (k + 1)] = np.column_stack((p, q))
        history.append(row.model_dump(mode="json"))
        if (k + 1) % 240 == 0:
            print(name, k + 1, round(time.perf_counter() - start, 1), flush=True)
    file = out / (name + ".npz")
    np.savez(file, load=x[:, :n], q=x[:, n : 2 * n], available=x[:, 2 * n :], pq=pq)
    save(out / (name + ".json"), history)
    return dict(
        name=name,
        seconds=time.perf_counter() - start,
        inputs_sha256=sha256(x.tobytes()).hexdigest(),
        npz_sha256=sha256(file.read_bytes()).hexdigest(),
        minute_sha256=sha256((out / (name + ".json")).read_bytes()).hexdigest(),
        network=op.network.model_dump(mode="json"),
        branches=identity.branch_ids,
        sampling=op.sampling.model_dump(mode="json"),
        purchased_mwh=sum(r["purchased_mwh"] for r in history),
        cost_cny=sum(
            r["purchase_cost_cny"] + r["throughput_cost_cny"] for r in history
        ),
        violations=sum(bool(r["violations"]) for r in history),
        terminal=op.energy,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--minutes", type=int, default=1440)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--seed", type=int, default=20261110)
    args = parser.parse_args()
    if not 0 < args.minutes <= 1440:
        parser.error("minutes must be in [1,1440]")
    begin = time.perf_counter()
    out = OUT / f"{args.seed}-{args.minutes}"
    out.mkdir(parents=True, exist_ok=True)
    case = catalog()
    names = case.network.members
    jobs = [(name, args.seed, args.minutes, out) for name in names]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(run_region, jobs))
    pq = sum(np.load(out / (name + ".npz"))["pq"] for name in names)
    p, q = pq.T
    limits = case.cluster_limits
    mag = np.hypot(p, q)
    pf = np.divide(np.abs(p), mag, out=np.ones_like(p), where=mag > 0)
    bad = (p > limits.import_limit_mw + 1e-8) | (pf < limits.min_power_factor - 1e-8)
    summary = dict(
        cluster_sha256=PIN,
        source=source_digest(),
        method=sha256(Path(__file__).read_bytes()).hexdigest(),
        seed=args.seed,
        minutes=args.minutes,
        regions=rows,
        elapsed=time.perf_counter() - begin,
        peak_mw=float(p.max()),
        minimum_pf=float(pf.min()),
        joint_violating_minutes=int(bad.reshape(-1, 60).any(1).sum()),
        sum_positive_mwh=sum(r["purchased_mwh"] for r in rows),
        positive_sum_mwh=float(np.maximum(0, p).sum() / 3600),
        cost_cny=sum(r["cost_cny"] for r in rows),
    )
    save(out / "baseline.json", summary)
    print({k: v for k, v in summary.items() if k != "regions"})


if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    main()
