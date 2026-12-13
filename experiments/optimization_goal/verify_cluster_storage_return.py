"""Test coupled import capacity, PCS inventory recovery and realized cost on three synthetic areas."""

import argparse
import json
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.inventory_fleet import (
    InventoryBaseline,
    prepare_inventory_baseline,
)
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.workflows.cluster_execution.api import replay_cluster_safety
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence
from oilfield_energy.workflows.research_case.contracts_fleet import (
    FleetNetworkObjective,
)
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkInventory
from oilfield_energy.workflows.simulation.prepared_fleet import (
    ClusterFleetProfile,
    FleetProfile,
)
from tests.support.network_inventory import catalog


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--limit", type=float, default=7.5)
    parser.add_argument("--periods", type=int, choices=range(4, 97), default=4)
    parser.add_argument(
        "--coordination",
        choices=["regional_offers", "joint"],
        default="regional_offers",
    )
    parser.add_argument("--peak", nargs=3, type=float, default=(950, 550, 150))
    args = parser.parse_args()
    source = source_digest()
    started = perf_counter()
    pack = catalog()
    pack["members"].append("c")
    pack["regions"].append({**pack["regions"][1], "id": "c", "title": "c"})
    pcs = next(
        row for row in pack["regions"][0]["resources"] if row["kind"] == "storage"
    )
    for region in pack["regions"]:
        region["resources"] = [{**pcs, "id": "pcs_" + region["id"]}]
    baseline = InventoryBaseline(
        datetime.fromisoformat("2026-11-25T11:00:00+08:00"), periods=args.periods
    )
    profiles = []
    for region, peak in zip(
        NetworkInventory.model_validate(pack).regions, args.peak, strict=True
    ):
        nodes, study = prepare_inventory_baseline(region, baseline)
        study = study.model_copy(
            update={
                "storage": tuple(
                    device.model_copy(update={"terminal_mwh": 1.0})
                    for device in study.storage
                ),
                "purchase_price": (50.0,) + (peak,) * (args.periods - 1),
                "terminal_energy_tolerance_mwh": 1e-5,
                "p_load_mw": ((2.0,),) * args.periods,
                "q_load_mvar": ((0.2,),) * args.periods,
            }
        )
        profile = FleetProfile(study, nodes, "0" * 64)
        profiles.append((region.id.upper(), profile))
    objective = FleetNetworkObjective(
        method="economic_reference_v1", coordination=args.coordination, source="test"
    )
    digest = sha256()
    for key, profile in profiles:
        digest.update(key.encode())
        digest.update(profile.study.model_dump_json().encode())
    scope = ClusterFleetProfile(
        tuple(profiles),
        args.limit,
        0.95,
        None,
        digest.hexdigest(),
        backup_mode="finite_study",
        network_objective=objective,
    )
    request = ResearchSimulationRequest.model_validate(
        {
            "scenario_type": "cluster_coordination",
            "region": "A",
            "steps": args.periods,
            "sample_step_seconds": 1,
            "disturbance": {"load_fraction": 0, "renewable_fraction": 0},
        }
    )
    result = run_simulation(request, input_case=scope)
    execution = result.cluster_execution
    path = args.output.with_suffix(".safety.json")
    encoded = execution.safety.model_dump_json().encode()
    with path.open("xb") as stream:
        stream.write(encoded)
    saved = ClusterSafetyEvidence.model_validate_json(path.read_bytes())
    minutes = replay_cluster_safety(saved)
    if (
        minutes != 15 * args.periods
        or saved.failure
        or result.cluster_objectives.metered_minutes != minutes
    ):
        raise ValueError("incomplete execution or metering")
    if source_digest() != source:
        raise ValueError("production source changed")
    minimum_p = float("inf")
    maximum_p = 0.0
    for step in saved.steps:
        if len(step.simulation) != 3 or step.external_continuation != "certified":
            raise ValueError("missing regional coverage")
        for trace in step.simulation:
            if (
                len(trace.interval_network) != 60
                or len(trace.interval_certified) != 60
                or not all(trace.interval_certified)
            ):
                raise ValueError("missing interval coverage")
        for row in zip(
            *(trace.interval_network for trace in step.simulation), strict=True
        ):
            minimum_p = min(minimum_p, sum(point.pcc_p_mw.low for point in row))
            maximum_p = max(maximum_p, sum(point.pcc_p_mw.high for point in row))
    if minimum_p < 0 or maximum_p > args.limit:
        raise ValueError("unproven joint import bounds")
    terminal = [state.storage_energy_mwh for state in saved.steps[-1].after]
    if any(abs(x - 1.0) > 1e-5 for group in terminal for x in group.values()):
        raise ValueError("terminal stock differs")
    report = {
        "scope": "synthetic_shared_import_limit",
        "peak": args.peak,
        "import_limit_mw": args.limit,
        "source_sha256": source,
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "profile_sha256": digest.hexdigest(),
        "safety_sha256": sha256(encoded).hexdigest(),
        "solver": result.solver,
        "policy": saved.domain.policy.model_dump(),
        "request": request.model_dump(mode="json"),
        "outcomes": result.cluster_objectives.model_dump(),
        "replayed_minutes": minutes,
        "terminal_mwh": terminal,
        "import_bounds_mw": [minimum_p, maximum_p],
        "seconds": perf_counter() - started,
        "first_plan": execution.rolling_updates[0].p_target_mw,
        "backup": {
            step.minute: step.reason for step in saved.steps if step.source == "backup"
        },
    }
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(report["outcomes"])


if __name__ == "__main__":
    main()
