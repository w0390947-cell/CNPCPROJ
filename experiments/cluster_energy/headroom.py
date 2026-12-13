"""Assess structural bottlenecks. All counterfactuals are offline bounds, never dispatches."""

import argparse
import json
from time import perf_counter
import numpy as np
from .baseline import OUT, HERE, save, setup, PIN
from .bounds import one, checked
from .schedule import split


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
        raise ValueError("unmatched case")
    rows = []
    feeders = []
    for row in base["regions"]:
        name = row["name"]
        data = checked(out, row)
        op, _, identity = setup(name, seed)
        study = op.study

        def mean(indices, key):
            return data[key][:, indices].reshape(96, 900, -1).sum(axis=2).mean(axis=1)

        load = mean(list(range(data["load"].shape[1])), "load")
        gen = mean(list(op.wind) + list(op.pv), "available")
        if np.max(abs(data["load"][:, op.network.slack])) > 1e-12:
            raise ValueError("slack load unallocated")
        for g in split(op):
            batteries = tuple(op.rows[i] for i in g.batteries)
            terminal = {b.id: row["terminal"][b.id] for b in batteries}
            feeders.append(
                dict(
                    region=name,
                    branch=identity.branch_ids[g.root],
                    mwh=one(
                        study.model_copy(update={"storage": batteries}),
                        mean(g.buses, "load"),
                        mean(g.renewables, "available"),
                        terminal,
                    ),
                )
            )

        # With constant power ratings the battery can never add more than 24 Pmax.
        # Extra capacity above this stops binding. Initial and final MWh stay fixed.
        def floor(**kwargs):
            assets = tuple(
                b.model_copy(update={k: fn(b) for k, fn in kwargs.items()})
                for b in study.storage
            )
            return one(
                study.model_copy(update={"storage": assets}), load, gen, row["terminal"]
            )

        def more_space(b):
            return b.capacity_mwh + 24 * b.power_mw

        # For arbitrary PCS power and unchanged storage extrema, the most
        # it can supply over any prefix is initial inventory above minimum.
        # Retain a one-second allowance for the existing sampled PCS here.
        allowance = sum(b.power_mw for b in study.storage) / 3600
        stock = sum(b.initial_mwh - b.minimum_mwh for b in study.storage)
        deficit = np.cumsum(load - gen) / 4
        rows.append(
            dict(
                region=name,
                installed=floor(),
                perfect_efficiency=floor(
                    eta_charge=lambda b: 1.0, eta_discharge=lambda b: 1.0
                ),
                extra_capacity=floor(capacity_mwh=more_space),
                ideal_buffer_fixed_start=max(
                    0.0, float(deficit.max()) - stock, float(deficit[-1])
                )
                - allowance,
                unlimited_time_shift=max(0.0, float(deficit[-1]) - allowance),
                no_storage=one(study.model_copy(update={"storage": ()}), load, gen, {}),
            )
        )
    ref = base["sum_positive_mwh"]
    totals = {k: sum(r[k] for r in rows) for k in rows[0] if k != "region"}
    totals["separate_feeders"] = sum(f["mwh"] for f in feeders)
    report = dict(
        seed=seed,
        scope="optimistic_energy_bounds_only",
        regions=rows,
        feeders=feeders,
        scenarios={
            k: dict(floor_mwh=v, upper_pct=100 * (1 - v / ref), gap_mwh=v - 0.9 * ref)
            for k, v in totals.items()
        },
        seconds=perf_counter() - start,
    )
    save(HERE / f"headroom-{seed}.json", report)
    print(report["scenarios"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20261110)
    assess(parser.parse_args().seed)
