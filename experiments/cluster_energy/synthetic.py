"""Three two-bus areas. Always retain all predeclared combinations and the production local rules."""

from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
import os

import numpy as np
from oilfield_energy.bootstrap.adapters.inventory_fleet import (
    InventoryBaseline,
    prepare_inventory_baseline,
)
from oilfield_energy.bootstrap.adapters.local_operation import prepare_local_region
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.research_case.contracts_inventory import InventoryRegion
from oilfield_energy.workflows.research_case.contracts_fleet import (
    SingleFleetProfile,
    SvgPowerFactorControl,
)
from oilfield_energy.workflows.research_case.contracts import LocalOperatingRules
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from .baseline import ROOT, OUT, HERE, save, run_region
from .trial import run, score

CASES = {"cloud": 0.45, "mixed": 0.70, "clear": 0.95}
SITES = {
    "north": (2.0, 1.25, 1.25),
    "centre": (2.0, 2.25, 1.25),
    "south": (2.0, 3.25, 1.25),
}


def make(name, sun):
    load, pv, wind = SITES[name]
    region = InventoryRegion.model_validate(
        dict(
            id=name,
            title=name,
            boundary="synthetic",
            notes=[],
            meters=[],
            impedances=[],
            diagram_caption="two buses",
            diagram_width=10,
            diagram_height=10,
            nodes=[
                dict(
                    id=k,
                    name=k,
                    station=name,
                    voltage_kv=35 if k == "slack" else 10,
                    external=k == "slack",
                )
                for k in ("slack", "plant")
            ],
            branches=[
                dict(
                    name="transformer",
                    start="slack",
                    end="plant",
                    rating_mva=5.0,
                    source="synthetic",
                )
            ],
            resources=[
                dict(
                    id="gen_" + k,
                    name=k,
                    node="plant",
                    kind=k,
                    capacity=limit,
                    energy_mwh=2 if k == "storage" else None,
                    source="synthetic",
                )
                for k, limit in [
                    ("wind", wind),
                    ("pv", 1000 * pv),
                    ("storage", 1.0),
                    ("svg", 1.5),
                ]
            ],
        )
    )
    region, s = prepare_inventory_baseline(
        region,
        InventoryBaseline(
            datetime.fromisoformat("2025-09-01T00:00:00+08:00"), periods=96
        ),
    )
    clock = np.arange(96) * 0.25
    demand = load * (
        1 + 0.1 * np.sin((clock - 6) * np.pi / 12) + 0.05 * np.cos(clock * np.pi / 6)
    )
    solar = pv * sun * np.maximum(0, np.sin((clock - 6) * np.pi / 12))
    breeze = wind * (0.4 + 0.16 * np.sin(clock * np.pi / 6))
    # Keep the complete, unaltered daily 1 MW, 2 MWh production schedule.
    source = json.loads((ROOT / "shaji/frozen-input.json").read_bytes())["case"][
        "fleet_profile"
    ]
    rules = LocalOperatingRules.model_validate(source["local_rules"])
    rules = rules.model_copy(
        update={
            "storage_schedule_mw": {"gen_storage": rules.storage_schedule_mw["ess_px"]}
        }
    )
    control = SvgPowerFactorControl(
        target=0.95,
        meter_source="transformer",
        branch_id=name + "-branch-1",
        bus_id="plant",
    )
    updates = dict(
        p_load_mw=[(0.0, v) for v in demand],
        q_load_mvar=[(0.0, 0.22 * v) for v in demand],
        wind=[s.wind[0].model_copy(update={"available_mw": tuple(breeze)})],
        pv=[s.pv[0].model_copy(update={"available_mw": tuple(solar)})],
        local_rules=rules,
        svg=[s.svg[0].model_copy(update={"power_factor_control": control})],
        assumptions={
            "source": "synthetic sinusoidal demand, wind and PV; archived 1 MW local schedule"
        },
    )
    study = SingleFleetProfile.model_validate({**s.model_dump(), **updates})
    data = study.model_dump_json()
    profile = FleetProfile(study, region, sha256(data.encode()).hexdigest())
    policy = SecondInputPolicy(
        step_seconds=1,
        seed=20261110,
        correlation_seconds=30,
        load_fraction=0.002,
        renewable_fraction=0.01,
    )
    return prepare_local_region(profile, name.upper(), policy, cluster=True)


def simulate(job):
    case, name = job
    op = make(name, CASES[case])
    folder = OUT / "synthetic" / case
    folder.mkdir(exist_ok=True, parents=True)
    save(folder / (name + "-input.json"), op[0].study.model_dump(mode="json"))
    row = run_region((name, 20261110, 1440, folder), custom=op)
    report, pq = run(
        (row, 20261110, "knots", 0, 1440, 1, 0.01, 6),
        custom=(folder, make(name, CASES[case])),
    )
    report.update(
        baseline_seconds=row["seconds"],
        baseline_violation_minutes=row["violations"],
        input_sha256=row["inputs_sha256"],
    )
    return report, pq


def main():
    jobs = [(case, name) for case in CASES for name in SITES]
    with ProcessPoolExecutor(max_workers=3) as pool:
        results = dict(zip(jobs, pool.map(simulate, jobs), strict=True))
    summary = {}
    for case in CASES:
        rows = [results[case, name][0] for name in SITES]
        totals = {
            k: sum(r[k] for r in rows)
            for k in (
                "original_mwh",
                "candidate_mwh",
                "original_cost",
                "candidate_cost",
            )
        }
        totals["reduction_pct"] = 100 * (
            1 - totals["candidate_mwh"] / totals["original_mwh"]
        )
        totals["joint"] = score(sum(results[case, name][1] for name in SITES), 15, 0.95)
        print(case, totals)
        summary[case] = dict(summary=totals, regions=rows)
    save(HERE / "synthetic-results.json", summary)


if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    main()
