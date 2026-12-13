"""Ceilings for the matched cluster day. Only this diagnostic can use future realizations."""

import argparse
import json
from hashlib import sha256
from time import perf_counter

import numpy as np
from tools.screen_yanan_economic_headroom import solve_slot_relaxation
from .baseline import HERE, OUT, PIN, save, setup


def checked(out, row):
    name = row["name"]
    file = out / (name + ".npz")
    if (
        sha256(file.read_bytes()).hexdigest() != row["npz_sha256"]
        or sha256((out / (name + ".json")).read_bytes()).hexdigest()
        != row["minute_sha256"]
    ):
        raise ValueError("Input identity changed")
    data = dict(np.load(file))
    step = row["sampling"].get("step_seconds", 1)
    if (
        abs(np.maximum(0, data["pq"][:, 0]).sum() * step / 3600 - row["purchased_mwh"])
        > 1e-8
    ):
        raise ValueError("Independent billing mismatch")
    return data


def one(study, demand, available, terminal):
    return solve_slot_relaxation(
        study,
        demand,
        available,
        sample_seconds=1,
        terminal_mwh=terminal,
        minimize_cost=False,
        relax_storage_sampling=True,
        slot_minutes=15,
    )


def solve(seed):
    start = perf_counter()
    out = OUT / f"{seed}-1440"
    baseline = json.loads((out / "baseline.json").read_bytes())
    if (
        baseline["cluster_sha256"] != PIN
        or baseline["minutes"] != 1440
        or baseline["seed"] != seed
    ):
        raise ValueError("Only the pinned full day is comparable")
    rows = []
    loads = []
    renewables = []
    batteries = []
    terminal = {}
    for row in baseline["regions"]:
        name = row["name"]
        data = checked(out, row)
        op, _, _ = setup(name, seed)
        if len(data["pq"]) != 86400 or any(b.r_pu < 0 for b in op.network.branches):
            raise ValueError("Bound requires passive network and complete intervals")
        demand = data["load"].sum(1).reshape(96, 900).mean(1)
        available = (
            data["available"][:, list(op.wind) + list(op.pv)]
            .sum(1)
            .reshape(96, 900)
            .mean(1)
        )
        study = op.study
        loads.append(demand)
        renewables.append(available)
        for b in study.storage:
            key = name + "/" + b.id
            batteries.append(b.model_copy(update={"id": key}))
            terminal[key] = row["terminal"][b.id]
        floor = one(study, demand, available, row["terminal"])
        # A separate analytic cut: each interval's attainable discharge cannot exceed
        # installed MW. Even if SOC were reset every interval the residual is imported.
        pmax = sum(b.power_mw for b in study.storage)
        cut = np.maximum(0, demand - available - pmax).sum() / 4
        free = one(study, demand, available, None)
        if cut > floor + 96 * pmax / 3600 + 1e-7 or free > floor + 1e-7:
            raise ArithmeticError("Inconsistent bounds")
        rows.append(
            dict(
                region=name,
                baseline=row["purchased_mwh"],
                cost=row["cost_cny"],
                demand=demand.sum() / 4,
                renewable=available.sum() / 4,
                lossless_mwh=floor,
                free_end_mwh=free,
                instant_cut_mwh=cut,
                reduction_upper_pct=100 * (1 - floor / row["purchased_mwh"]),
                initial_mwh={b.id: b.initial_mwh for b in study.storage},
                terminal_mwh=row["terminal"],
            )
        )
    total = baseline["sum_positive_mwh"]
    if len(rows) != 6 or abs(sum(r["baseline"] for r in rows) - total) > 1e-8:
        raise ValueError("Missing member")
    floor = sum(r["lossless_mwh"] for r in rows)
    pooled = one(
        study.model_copy(update={"storage": tuple(batteries)}),
        sum(loads),
        sum(renewables),
        terminal,
    )
    result = dict(
        pin=PIN,
        seed=seed,
        sections=rows,
        seconds=perf_counter() - start,
        baseline_mwh=total,
        net_positive_mwh=baseline["positive_sum_mwh"],
        target_mwh=0.9 * total,
        lower_bound_mwh=floor,
        missing_mwh=floor - 0.9 * total,
        reduction_upper_pct=100 * (1 - floor / total),
        free_end_lower_bound_mwh=sum(r["free_end_mwh"] for r in rows),
        hypothetical_unrestricted_exchange_floor_mwh=pooled,
        hypothetical_reduction_upper_pct=100 * (1 - pooled / total),
        baseline_sha256=sha256((out / "baseline.json").read_bytes()).hexdigest(),
    )
    save(HERE / f"ceiling-{seed}.json", result)
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20261110)
    solve(parser.parse_args().seed)
