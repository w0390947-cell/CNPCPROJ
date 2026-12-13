"""Screen regional Q control at fixed forecast active outputs before dynamic simulation."""

import argparse
import json
from functools import lru_cache
from hashlib import file_digest, sha256
from math import acos, tan
from pathlib import Path

import ijson
import numpy as np
from scipy.optimize import minimize

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.resources.api import midpoint_state
from oilfield_energy.workflows.cluster_execution.contracts import ClusterContinuation, ClusterSafetyDomain


def propose(region, state, forecast, weight, inverters=False):
    grid = region.network
    resources = region.devices.resources
    indices, bounds = [], []
    for i, device in enumerate(resources):
        if not inverters and device.kind != "svg":
            continue
        cap = max(0.0, device.s_mva**2 - state.p_mw[i]**2) ** .5
        if device.q_over_p is not None:
            cap = min(cap, device.q_over_p * abs(state.p_mw[i]))
        low, high = max(-cap, device.q.low), min(cap, device.q.high)
        if high > low:
            indices.append(i)
            bounds.append((low, high))
    p = [(v.low + v.high) / 2 for v in forecast.load_p_mw]
    q = [(v.low + v.high) / 2 for v in forecast.load_q_mvar]
    for i, device in enumerate(resources):
        bus = grid.buses.index(device.bus)
        p[bus] -= state.p_mw[i]
        if i not in indices:
            q[bus] -= state.q_mvar[i]
    axes = tuple(grid.buses.index(resources[i].bus) for i in indices)
    x0 = tuple(state.q_mvar[i] for i in indices)
    slope = tan(acos(grid.pf_min))

    @lru_cache(maxsize=96)
    def evaluate(x):
        demand = q.copy()
        for bus, value in zip(axes, x, strict=True):
            demand[bus] -= value
        point = radial_point_observation(grid, tuple(p), tuple(demand), branch_powers=True)
        v = np.array(point.voltage_pu)
        loss = point.pcc_p_mw - sum(p)
        deviation = sum(abs(v * v - 1))
        margin = [
            point.pcc_p_mw - grid.pcc_min_mw, grid.pcc_max_mw - point.pcc_p_mw,
            *(v - grid.voltage_min_pu), *(grid.voltage_max_pu - v),
        ]
        if grid.enforce_power_factor:
            margin.extend([point.pcc_p_mw * slope + sign * point.pcc_q_mvar for sign in (-1, 1)])
        for line, sending, receiving in zip(grid.branches, point.sending_mva, point.receiving_mva, strict=True):
            margin.extend((line.rating_mva - sending, line.rating_mva - receiving))
        return loss, deviation, np.array(margin)

    before = evaluate(x0)
    x = x0
    status = "fixed"
    if x0:
        def cost(trial):
            loss, dev, _ = evaluate(tuple(trial))
            return 100 * (loss + weight * dev)

        result = minimize(
            cost, x0, bounds=bounds, method="SLSQP", options={"ftol": 1e-7, "maxiter": 35},
            constraints={"type": "ineq", "fun": lambda z: evaluate(tuple(z))[2]},
        )
        status = str(result.message)
        if np.all(np.isfinite(result.x)) and min(evaluate(tuple(result.x))[2]) >= -1e-8 and cost(result.x) < cost(x0):
            x = tuple(result.x)
    after = evaluate(x)
    return {
        "region": region.region, "buses": len(grid.buses) - 1, "status": status,
        "original_loss_mw": before[0], "loss_mw": after[0], "original_deviation": before[1],
        "deviation": after[1], "q_mvar": {resources[i].resource_id: value for i, value in zip(indices, x, strict=True)},
    }


def read_backup(path):
    with path.open("rb") as stream:
        domain = ClusterSafetyDomain.model_validate(next(ijson.items(stream, "domain", use_float=True)))
        stream.seek(0)
        plan = ClusterContinuation.model_validate(next(ijson.items(stream, "initial_continuation", use_float=True)))
    if plan.context_id != domain.context_id or plan.start_minute != 0:
        raise ValueError("inconsistent initial backup")
    return domain, plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--step", type=int, default=15)
    parser.add_argument("--inverters", action="store_true")
    parser.add_argument("--weights", nargs="+", type=float, default=[0, .01, .1, 1])
    args = parser.parse_args()
    domain, plan = read_backup(args.archive)
    rows = []
    for minute in range(args.step - 1, len(plan.commands), args.step):
        for weight in args.weights:
            r = [propose(region, midpoint_state(box), region.forecasts[minute], weight, args.inverters)
                 for region, box in zip(domain.regions, plan.steps[minute].endpoints, strict=True)]
            n = sum(v["buses"] for v in r)
            print(minute, weight, *(round(sum(v[key] for v in r) / divisor, 7)
                                    for key, divisor in (("original_loss_mw", 1), ("loss_mw", 1),
                                                         ("original_deviation", n), ("deviation", n))), flush=True)
            rows.append({"minute": minute, "weight": weight, "regions": r})
    with args.archive.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    with args.output.open("x", encoding="utf8") as out:
        json.dump({"scope": "forecast_snapshots_only", "inverters": args.inverters, "rows": rows,
                   "source_sha256": source_digest(),
                   "archive_sha256": digest, "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest()},
                  out, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
