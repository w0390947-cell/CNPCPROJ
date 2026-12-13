"""Bind a selected preparation handoff to an identical archived execution plan."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.research_catalog import freeze_network
from oilfield_energy.service import ResearchSimulationRequest
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("selector_report", type=Path)
    parser.add_argument("handoff", type=Path)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("archived_plan", type=Path)
    parser.add_argument("archived_execution", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    selection = json.loads(args.selector_report.read_bytes())
    selected = args.selector_report.with_suffix(".plan.json").read_bytes()
    handoff = args.handoff.read_bytes()
    previous = args.archived_plan.read_bytes()
    case = (args.matched_case / "case.json").read_bytes()
    submission = (args.matched_case / "submission.json").read_bytes()
    execution = args.archived_execution.read_bytes()
    new, reference = json.loads(selected), json.loads(previous)
    frozen_handoff, frozen_request = json.loads(handoff), json.loads(submission)
    archived = json.loads(execution)
    digests = {
        name: sha256(data).hexdigest()
        for name, data in (("selected_plan", selected), ("handoff", handoff), ("archived_plan", previous),
                           ("case", case), ("request", submission), ("archived_execution", execution))
    }
    if (
        digests["selected_plan"] != selection["selected_plan_sha256"]
        or digests["handoff"] != new["handoff_sha256"]
        or digests["handoff"] != selection["input_sha256"]
        or new["frozen_revision"] != frozen_handoff["study_revision"]
        or new["source_sha256"] != selection["source_sha256"]
        or digests["archived_plan"] != archived["plan_sha256"]
        or digests["case"] != archived["case_sha256"]
        or digests["request"] != archived["request_sha256"]
        or reference["frozen_revision"] != frozen_request["expected_revision"]
    ):
        raise ValueError("selected or archived provenance does not match its recorded input")

    replay_case = NetworkResearchCase.model_validate_json(case)
    if freeze_network(replay_case)[0] != reference["frozen_revision"]:
        raise ValueError("archived case bytes do not represent the declared revision")
    source_domain = UnifiedDomain.model_validate(new["domain"])
    replay_domain = UnifiedDomain.model_validate(reference["domain"])
    source_backup, replay_backup = source_domain.finite_backup, replay_domain.finite_backup
    if source_backup is None or replay_backup is None or replay_case.fleet_profile is None:
        raise ValueError("both plans need an actual finite backup and a frozen fleet profile")
    # A comparison diagnostic records how a plan was selected. Commands, constraints,
    # pricing, forecasts, availability, and initial state must match in full.
    if (
        source_backup.model_copy(update={"purchase_comparison": None})
        != replay_backup.model_copy(update={"purchase_comparison": None})
        or source_domain.model_copy(update={"finite_backup": None})
        != replay_domain.model_copy(update={"finite_backup": None})
        or new["initial"] != reference["initial"]
    ):
        raise ValueError("the selected plan and archived plan produce different execution inputs")

    recipe = json.loads(frozen_handoff["handoff"]["input_record"]["input_snapshot_json"])
    study = replay_case.fleet_profile.model_dump(mode="json")
    planned = recipe["study"]
    if {key: row for key, row in planned.items() if key != "storage"} != {
        key: row for key, row in study.items() if key != "storage"
    }:
        raise ValueError("the published load, availability, price or clock differs")
    for left, right in zip(planned["storage"], study["storage"], strict=True):
        if {key: value for key, value in left.items() if key != "terminal_mwh"} != {
            key: value for key, value in right.items() if key != "terminal_mwh"
        }:
            raise ValueError("archived physical storage parameters differ")
    handoff_request = ResearchSimulationRequest.model_validate(frozen_handoff["request"])
    replay_request = ResearchSimulationRequest.model_validate(frozen_request["request"])
    for field in ("sample_step_seconds", "disturbance", "steps", "storage_enabled", "events"):
        if getattr(handoff_request, field) != getattr(replay_request, field):
            raise ValueError(f"archived physical request differs at {field}")
    if replay_case.device_command_events or replay_case.execution_events:
        raise ValueError("replay would contain command or execution overrides")
    if len(source_backup.commands) != selection["minutes"] or (
        archived["point_bill"]["metered_minutes"] != len(source_backup.commands)
    ):
        raise ValueError("the archived replay must cover the entire selected plan")

    with args.output.open("x", encoding="utf-8") as target:
        json.dump({
            "scope": "physical_input_equivalence_to_the_archived_native_closed_loop",
            "sha256": digests,
            "selector_source_sha256": selection["source_sha256"],
            "archived_execution_source_sha256": archived["code_sha256"],
            "selector_revision": new["frozen_revision"],
            "matched_case_revision": reference["frozen_revision"],
            "identical_commands": len(source_backup.commands),
            "identical_storage_tasks": len(source_domain.energy_tasks),
            "required_receiving_branches": source_backup.required_receiving_branches,
            "archived_bill": archived["point_bill"],
        }, target, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
