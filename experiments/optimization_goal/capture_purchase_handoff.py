"""Capture a matched ordinary purchase plan before expensive native execution."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.research_catalog import freeze_network
from oilfield_energy.bootstrap.adapters.single_fleet_input import verify_fleet_profile
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.service import ResearchSimulationRequest, run_simulation
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile


class Captured(Exception):
    """The live callback has received the full opening handoff."""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    raw = (args.folder / "case.json").read_bytes()
    case = NetworkResearchCase.model_validate_json(raw)
    submission = (args.folder / "submission.json").read_bytes()
    envelope = json.loads(submission)
    revision = freeze_network(case)[0]
    request = ResearchSimulationRequest.model_validate(envelope["request"])
    study = case.fleet_profile
    if (
        revision != envelope["expected_revision"] or study is None or len(case.network.regions) != 1
        or request.solver.single_objective != "purchased_energy" or request.sample_step_seconds != 1
        or request.steps != study.periods or case.execution_events or case.device_command_events or request.events
    ):
        raise ValueError("requires a matching frozen purchase study without command or load overrides")
    region, = case.network.regions
    verify_fleet_profile(study, region)
    profile = FleetProfile(
        study, region, revision, storage_energy_events=profile_energy_events(study, region.id, case.storage_energy_events),
    )
    source = source_digest()
    start = perf_counter()

    def receive(event):
        if event["kind"] != "initial":
            return
        if source_digest() != source:
            raise ValueError("source changed before the handoff")
        domain = event["domain"]
        backup = domain.get("finite_backup")
        report = {
            "scope": "ordinary_purchase_handoff_before_native_execution",
            "source_sha256": source, "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "case_sha256": sha256(raw).hexdigest(), "request_sha256": sha256(submission).hexdigest(),
            "frozen_revision": revision, "elapsed_seconds": perf_counter() - start,
            "domain": domain, "initial": event["initial"], "input_record": event["input_record"],
        }
        with args.output.open("x", encoding="utf8") as stream:
            json.dump(report, stream, ensure_ascii=False, allow_nan=False)
        if not backup or not backup.get("required_receiving_branches"):
            raise ValueError("no scoped backup at ordinary handoff")
        print(region.id, len(backup["commands"]), backup["required_receiving_branches"], flush=True)
        raise Captured

    try:
        run_simulation(request, input_case=profile, live_callback=receive)
    except Captured:
        return
    raise ValueError("service did not publish the initial handoff")


if __name__ == "__main__":
    main()
