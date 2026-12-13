"""Independent, optimistic 15 min hourly-energy flow benchmark in an isolated oemof env."""

from pathlib import Path
import json
import time
from hashlib import sha256

import numpy as np
import pandas as pd
import pyomo.environ as pm
from oemof import solph as so

OUT = Path(__file__).parent
ART = Path("artifacts/cluster-energy/20261110-1440")
ARCH = Path("archives/runs/yanan-single-current/20261203T175546Z")


def probe(components, baseline, transfer=None):
    start = time.perf_counter()
    es = so.EnergySystem(
        timeindex=pd.date_range("2025-09-01", periods=97, freq="15min"),
        infer_last_interval=False,
    )
    buses = []
    grid = []
    batteries = []
    gens = []
    loads = []
    for ix, members in enumerate(components):
        b = so.Bus(label=f"bus{ix}")
        buses.append(b)
        source = so.components.Source(
            label=f"imports{ix}", outputs={b: so.flows.Flow(variable_costs=1)}
        )
        grid.append(source)
        es.add(b, source)
        total = np.zeros(96)
        potential = np.zeros(96)
        for name in members:
            profile = json.loads((ARCH / name / "frozen-input.json").read_bytes())[
                "case"
            ]["fleet_profile"]
            row = next(r for r in baseline["regions"] if r["name"] == name)
            f = ART / (name + ".npz")
            if sha256(f.read_bytes()).hexdigest() != row["npz_sha256"]:
                raise ValueError("sample file changed")
            with np.load(f) as a:
                count = len(profile["wind"]) + len(profile["pv"])
                total += a["load"].sum(1).reshape(96, 900).mean(1)
                potential += a["available"][:, :count].sum(1).reshape(96, 900).mean(1)
            for unit in profile["storage"]:
                e = unit["capacity_mwh"]
                p = unit["power_mw"]
                if abs(row["terminal"][unit["id"]] - unit["initial_mwh"]) > 1e-7:
                    raise ValueError("requires matched terminal")
                battery = so.components.GenericStorage(
                    label=name + unit["id"],
                    nominal_capacity=e,
                    initial_storage_level=unit["initial_mwh"] / e,
                    min_storage_level=unit["minimum_mwh"] / e,
                    balanced=True,
                    inflow_conversion_factor=unit["eta_charge"],
                    outflow_conversion_factor=unit["eta_discharge"],
                    inputs={b: so.flows.Flow(nominal_capacity=p)},
                    outputs={b: so.flows.Flow(nominal_capacity=p)},
                )
                es.add(battery)
                batteries.append((b, battery, unit))
        loads.append(total)
        gen = so.components.Source(
            label=f"gen{ix}",
            outputs={b: so.flows.Flow(nominal_capacity=1, maximum=potential)},
        )
        es.add(
            gen,
            so.components.Sink(
                label=f"demand{ix}",
                inputs={b: so.flows.Flow(nominal_capacity=1, fix=total)},
            ),
        )
        gens.append(gen)
    model = so.Model(es)
    model.mode = pm.Var(range(len(batteries)), model.TIMESTEPS, domain=pm.Binary)
    model.exclusion = pm.ConstraintList()
    for i, (b, bat, spec) in enumerate(batteries):
        for t in model.TIMESTEPS:
            model.exclusion.add(
                model.flow[bat, b, t] <= spec["power_mw"] * model.mode[i, t]
            )
            model.exclusion.add(
                model.flow[b, bat, t] <= spec["power_mw"] * (1 - model.mode[i, t])
            )
    for key in ["dual", "rc", "slack"]:
        if hasattr(model, key) and getattr(model, key) is None:
            delattr(model, key)
    solver = pm.SolverFactory("highs")
    solver.options.update({"time_limit": 30, "mip_rel_gap": 1e-8, "threads": 2})
    sol = solver.solve(model, load_solutions=False)
    if sol.solver.termination_condition != pm.TerminationCondition.optimal:
        raise RuntimeError(str(sol.solver))
    model.solutions.load_from(sol)

    def flow(a, b):
        return np.array([pm.value(model.flow[a, b, t]) for t in range(96)])

    balance = np.array(
        [
            flow(g, b) + flow(r, b) - d
            for g, r, b, d in zip(grid, gens, buses, loads, strict=True)
        ]
    )
    total = sum(flow(g, b).sum() / 4 for g, b in zip(grid, buses, strict=True))
    for b, bat, spec in batteries:
        c = flow(b, bat)
        d = flow(bat, b)
        balance[buses.index(b)] += d - c
        e = (
            spec["initial_mwh"]
            + np.cumsum(spec["eta_charge"] * c - d / spec["eta_discharge"]) / 4
        )
        if (
            max(np.minimum(c, d)) > 1e-7
            or abs(e[-1] - spec["initial_mwh"]) > 1e-6
            or min(e) < spec["minimum_mwh"] - 1e-6
            or max(e) > spec["capacity_mwh"] + 1e-6
        ):
            raise ArithmeticError("Inventory validation failed")
    if abs(balance).max() > 1e-6:
        raise ArithmeticError("flow residual")
    return dict(
        components=components,
        seconds=time.perf_counter() - start,
        optimal_import_mwh=total,
        ideal_reduction_pct=100 * (1 - total / baseline["sum_positive_mwh"]),
        max_residual_mw=abs(balance).max(),
    )


if __name__ == "__main__":
    baseline = json.loads((ART / "baseline.json").read_bytes())
    names = [r["name"] for r in baseline["regions"]]
    variants = [
        [[k] for k in names],
        [["xinghe"], ["yushu"], ["huaziping", "pingqiao"], ["shaji", "xinzhai"]],
        [names],
    ]
    result = [probe(groups, baseline) for groups in variants]
    print(result)
    (OUT / "solph.json").write_text(json.dumps(result, indent=2), encoding="utf8")
