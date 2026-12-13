"""Offline diagnostic only. Relax job shifting to lossless divisible load, within region."""

import argparse
import json
from time import perf_counter
import numpy as np
from scipy.sparse import coo_matrix
from scipy.optimize import linprog
from .baseline import OUT, HERE, PIN, save, setup
from .bounds import checked


def solve(inputs, target, window, objective):
    # x[0] is a common relative cap on increases and decreases from each
    # region's load. Fleet objective constrains purchases across regions.
    bounds = [(0, 0 if objective == "fixed" else 1)]
    cost = [float(objective == "fraction")]
    eq = []
    inequality = []
    meters = {}
    shifts = {}

    def var(lo=0.0, hi=None, weight=0.0):
        cost.append(weight)
        bounds.append((lo, hi))
        return len(cost) - 1

    for name, (d, g, assets, terminal) in inputs.items():
        shifts[name] = []
        meters[name] = []
        stock = {}
        net = {}
        for t, (load, gen) in enumerate(zip(d, g, strict=True)):
            imp = var(weight=0.25 if objective in ("fixed", "max") else 0)
            down = var(weight=0.25 if objective == "moved" else 0)
            up = var()
            meters[name].append(imp)
            shifts[name].append(down)
            inequality.extend([({i: 1, 0: -load}, 0) for i in (down, up)])
            net[down] = 1
            net[up] = -1
            if (t + 1) % (window * 4) == 0:
                eq.append((net, 0))
                net = {}
            balance = {imp: -1, down: -1, up: 1}
            for a in assets:
                c = var(0, a.power_mw)
                h = var(0, a.power_mw)
                e = (
                    var(terminal[a.id], terminal[a.id])
                    if t == 95
                    else var(a.minimum_mwh, a.capacity_mwh)
                )
                balance[c] = 1
                balance[h] = -1
                energy = {c: -0.25 * a.eta_charge, h: 0.25 / a.eta_discharge, e: 1}
                if t:
                    energy[stock[a.id]] = -1
                eq.append((energy, 0 if t else a.initial_mwh))
                stock[a.id] = e
            inequality.append(
                (balance, gen - load + sum(a.power_mw for a in assets) / 900)
            )
        if net:
            raise ValueError("window does not partition the day")
    if objective not in ("fixed", "max"):
        inequality.append(({i: 0.25 for m in meters.values() for i in m}, target))

    def matrix(rows):
        triplets = [(j, i, v) for j, (r, _) in enumerate(rows) for i, v in r.items()]
        a, b, c = zip(*triplets, strict=True)
        return coo_matrix((c, (a, b)), shape=(len(rows), len(cost))).tocsr(), np.array(
            [v for _, v in rows]
        )

    a, b = matrix(inequality)
    f, h = matrix(eq)
    sol = linprog(cost, a, b, f, h, bounds, method="highs")
    if not sol.success:
        if sol.status == 2:
            return {"feasible": False}
        raise ValueError(sol.message)
    x = sol.x
    if max((a @ x - b).max(), abs(f @ x - h).max()) > 1e-6:
        raise ArithmeticError("LP residual")
    return dict(
        feasible=True,
        objective=sol.fun,
        purchased_mwh=sum(x[m].sum() / 4 for m in meters.values()),
        moved_mwh={k: x[m].sum() / 4 for k, m in shifts.items()},
    )


def assess(seed):
    start = perf_counter()
    out = OUT / f"{seed}-1440"
    base = json.loads((out / "baseline.json").read_bytes())
    if (
        base["cluster_sha256"] != PIN
        or base["seed"] != seed
        or base["minutes"] != 1440
        or len(base["regions"]) != 6
    ):
        raise ValueError("invalid input")
    inputs = {}
    for row in base["regions"]:
        name = row["name"]
        op = setup(name, seed)[0]
        data = checked(out, row)
        load = data["load"].sum(axis=1).reshape(96, 900).mean(1)
        gen = (
            data["available"][:, list(op.wind) + list(op.pv)]
            .sum(axis=1)
            .reshape(96, 900)
            .mean(1)
        )
        inputs[name] = load, gen, op.study.storage, row["terminal"]
    target = 0.9 * base["sum_positive_mwh"]
    fixed = solve(inputs, target, 24, "fixed")
    if (
        abs(
            fixed["objective"]
            - json.loads((HERE / f"ceiling-{seed}.json").read_bytes())[
                "lower_bound_mwh"
            ]
        )
        > 1e-6
    ):
        raise ArithmeticError("fixed LP mismatch")
    scenarios = {}
    for window in (1, 2, 4, 6, 8, 12, 24):
        r = {
            obj: solve(inputs, target, window, obj)
            for obj in ("max", "fraction", "moved")
        }
        scenarios[window] = r
        print(window, *(r[k].get("objective") for k in r))
    save(
        HERE / f"flex-{seed}.json",
        dict(
            seed=seed,
            scope="hypothetical_not_an_operating_result",
            target_mwh=target,
            fixed=fixed,
            windows=scenarios,
            seconds=perf_counter() - start,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20261110)
    assess(parser.parse_args().seed)
