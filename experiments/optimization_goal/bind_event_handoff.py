"""Match a service handoff to an independent selection with the same explicit events."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.research_catalog import freeze_network
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain


def bind(folder, handoff, selected):
    case_raw = (folder / "case.json").read_bytes()
    request_raw = (folder / "submission.json").read_bytes()
    case = NetworkResearchCase.model_validate_json(case_raw)
    revision = freeze_network(case)[0]
    study = case.fleet_profile
    actual = json.loads(handoff)
    check = json.loads(selected)
    fingerprints = dict(case=sha256(case_raw).hexdigest(), request=sha256(request_raw).hexdigest(),
                        archived_plan=sha256(handoff).hexdigest(), independent_plan=sha256(selected).hexdigest())
    if (study is None or not case.storage_energy_events or not study.storage
            or actual.get("scope") != "ordinary_purchase_handoff_before_native_execution"
            or actual["case_sha256"] != fingerprints["case"] or actual["request_sha256"] != fingerprints["request"]
            or not revision == json.loads(request_raw)["expected_revision"] == actual["frozen_revision"]
            == check["frozen_revision"] or actual["source_sha256"] != source_digest()
            or actual["initial"] != check["initial"]):
        raise ValueError("different opening, selector, request or case")
    domain = UnifiedDomain.model_validate(actual["domain"])
    reference = UnifiedDomain.model_validate(check["domain"])
    backup = domain.finite_backup
    count = study.step_minutes * study.periods
    if (domain != reference or backup is None or not backup.required_receiving_branches
            or backup.purchase_comparison is None or len(backup.commands) != count
            or len(domain.forecasts) != count):
        raise ValueError("ordinary and independent selection differ or lack comparison evidence")
    devices = {d.id: d for d in study.storage}
    events = {e.device_id: e for e in case.storage_energy_events}
    tasks = {t.resource_id: t for t in domain.energy_tasks}
    checkpoints = {c.storage_id: c for c in backup.checkpoints}
    if (not events.keys() == devices.keys() == tasks.keys() == checkpoints.keys()
            or not len(events) == len(case.storage_energy_events) == len(domain.energy_tasks)
            == len(backup.checkpoints) == len(study.storage)):
        raise ValueError("missing or duplicate terminal task")
    for key, event in events.items():
        item, task, checkpoint = devices[key], tasks[key], checkpoints[key]
        expected = (max(item.minimum_mwh, event.target_mwh - event.tolerance_mwh),
                    min(item.capacity_mwh, event.target_mwh + event.tolerance_mwh))
        if (not count == event.deadline_minute == task.deadline_step == checkpoint.minute
                or task.task_id != event.event_id or actual["initial"]["storage_energy_mwh"][key] != item.initial_mwh
                or not expected == (task.energy_mwh.low, task.energy_mwh.high)
                == (checkpoint.low_mwh, checkpoint.high_mwh)):
            raise ValueError(f"initial inventory, deadline or target differs for {key}")
    return dict(scope="ordinary_service_and_independent_event_selection", sha256=fingerprints,
                selector_source_sha256=actual["source_sha256"], independent_source_sha256=check["source_sha256"],
                identical_commands=count, identical_storage_tasks=len(events),
                required_receiving_branches=backup.required_receiving_branches, revision=revision,
                event_ids={key: event.event_id for key, event in events.items()},
                comparison=backup.purchase_comparison.model_dump(mode="json"),
                script_sha256=sha256(Path(__file__).read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("folder", "handoff", "selected", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    report = bind(args.folder, args.handoff.read_bytes(), args.selected.read_bytes())
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
