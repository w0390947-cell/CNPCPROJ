"""Independent necessary energy inequalities. No optimization library or power flow needed."""

import json
import argparse
import math
import numpy as np

from .baseline import OUT, HERE, save, catalog, setup
from .bounds import checked, one


def cuts(net_mwh, usable_mwh):
    """Disjoint deficit periods. Even an always-full fresh battery can only supply
    the usable capacity during a period (relax both efficiencies to one).
    """
    best, open_value, start = 0.0, -math.inf, 0
    prefix = 0.0
    history = [[]]
    for j, delta in enumerate(net_mwh):
        if best - prefix > open_value:
            open_value = best - prefix
            start = j
        prefix += delta
        new = prefix + open_value - usable_mwh
        if new > best:
            best = new
            history.append(history[start] + [(start, j + 1)])
        else:
            history.append(history[-1])
    return history[-1]


def assess(seed):
    path = OUT / f"{seed}-1440"
    base = json.loads((path / "baseline.json").read_bytes())
    groups = {}
    detail = {}
    for row in base["regions"]:
        name = row["name"]
        op = setup(name, seed)[0]
        arr = checked(path, row)
        # Directed integer nano-MW rounding on every bus and device. Each interval
        # boundary is a minute boundary. A degraded sampling correction of 2 Pmax
        # seconds per interval covers either endpoint in the linear transition.
        load = (
            np.floor(np.nextafter(arr["load"] * 1e9, -np.inf)).astype(np.int64).sum(1)
        )
        renewable = arr["available"][:, list(op.wind) + list(op.pv)]
        avail = np.ceil(np.nextafter(renewable * 1e9, np.inf)).astype(np.int64).sum(1)
        if (
            abs(
                (load - avail).sum() / 3.6e12
                - sum(
                    s["load_mw"] - s["pv_available_mw"] - s["wind_mw"]
                    for s in json.loads((path / (name + ".json")).read_bytes())
                )
                / 60
            )
            > 1e-5
        ):
            raise ValueError(
                "Energy ledger disagrees with wind and available PV in the baseline"
            )
        net = (load - avail).reshape(1440, 60).sum(1)
        capacity = sum(
            math.ceil(
                math.nextafter((b.capacity_mwh - b.minimum_mwh) * 3.6e12, math.inf)
            )
            + math.ceil(2 * b.power_mw * 1e9)
            + 4
            for b in op.study.storage
        )
        pairs = cuts(net / 3.6e12, capacity / 3.6e12)
        units = sum(int(net[i:j].sum()) - capacity for i, j in pairs)
        detail[name] = dict(
            bound_mwh=units / 3.6e12,
            intervals=pairs,
            usable_with_rounding_mwh=capacity / 3.6e12,
        )
        groups[name] = (load, avail, op.study, row["terminal"])

    def grouped(members):
        load = sum(groups[i][0] for i in members).reshape(96, 900).mean(1) / 1e9
        avail = sum(groups[i][1] for i in members).reshape(96, 900).mean(1) / 1e9
        storages = []
        end = {}
        for name in members:
            for b in groups[name][2].storage:
                key = name + "/" + b.id
                storages.append(b.model_copy(update={"id": key}))
                end[key] = groups[name][3][b.id]
        return one(
            groups[members[0]][2].model_copy(update={"storage": tuple(storages)}),
            load,
            avail,
            end,
        )

    sets = [{name} for name in groups]
    for tie in catalog().network.ties:
        connected = [
            c for c in sets if c.intersection({tie.first_region, tie.second_region})
        ]
        sets = [c for c in sets if c not in connected] + [set.union(*connected)]
    scenarios = {"all_catalog_ties_unlimited": sets}
    # No operating rights are assumed here. Discover which bridges could matter.
    for i, name in enumerate(groups):
        for name2 in list(groups)[i + 1 :]:
            scenarios[name + "+" + name2] = [{name, name2}] + [
                {k} for k in groups if k not in (name, name2)
            ]
    floors = {}
    cache = {}
    for label, components in scenarios.items():
        for comp in components:
            key = tuple(sorted(comp))
            if key not in cache:
                cache[key] = grouped(key)
        floors[label] = sum(cache[tuple(sorted(c))] for c in components)
    total = base["sum_positive_mwh"]
    cut = sum(r["bound_mwh"] for r in detail.values())
    result = dict(
        seed=seed,
        baseline=total,
        cut_mwh=cut,
        cut_upper_pct=100 * (1 - cut / total),
        sections=detail,
        diagnostic_only={
            k: dict(floor_mwh=v, upper_pct=100 * (1 - v / total))
            for k, v in sorted(floors.items(), key=lambda p: p[1])
        },
    )
    save(HERE / f"cuts-{seed}.json", result)
    print(cut, result["cut_upper_pct"], result["diagnostic_only"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=20261110)
    assess(parser.parse_args().seed)
