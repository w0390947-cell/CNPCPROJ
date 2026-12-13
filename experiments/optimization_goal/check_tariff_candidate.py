"""Attach only archived commands to a matched service request and check all event bounds."""

import argparse
import json
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceState
from oilfield_energy.workflows.single_execution.api import audit_finite_forecast
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain


def build(service, selection, binding):
    raw, saved, linked = (p.read_bytes() for p in (service, selection, binding))
    current, old, check = (json.loads(x) for x in (raw, saved, linked))
    if (
        check["sha256"]["archived_plan"] != sha256(raw).hexdigest()
        or check["selector_source_sha256"] != source_digest()
        or current["source_sha256"] != source_digest()
        or old["frozen_revision"] != current["frozen_revision"]
        or old["initial"] != current["initial"]
        or old["selected"] is not True
    ):
        raise ValueError("unmatched inputs")
    base, donor = (
        UnifiedDomain.model_validate(item["domain"]) for item in (current, old)
    )
    for key in type(base).model_fields:
        if key not in (
            "context_id",
            "devices",
            "finite_backup",
            "energy_task",
            "additional_energy_tasks",
        ):
            if getattr(base, key) != getattr(donor, key):
                raise ValueError("different operating assumptions: " + key)
    if (
        base.devices.model_copy(update={"context_id": donor.devices.context_id})
        != donor.devices
    ):
        raise ValueError("different device physics")
    source = donor.finite_backup
    target = base.finite_backup
    if (
        not source
        or not target
        or len(source.commands) != len(base.forecasts)
        or source.required_receiving_branches != target.required_receiving_branches
        or not target.required_receiving_branches
        or not target.checkpoints
    ):
        raise ValueError("mismatched forecast or incomplete branch/event scope")
    initial = MultiDeviceState.model_validate(current["initial"])
    candidate = target.model_copy(
        update={
            "commands": source.commands,
            "purchase_comparison": None,
            "source": source.source,
        }
    )
    domain = UnifiedDomain.model_validate(
        base.model_copy(update={"finite_backup": candidate}).model_dump()
    )
    if (
        domain.energy_tasks != base.energy_tasks
        or domain.finite_backup.checkpoints != target.checkpoints
        or domain.finite_backup.commands != source.commands
    ):
        raise ValueError("task, checkpoint or command changed")
    print("Auditing", len(source.commands), "minute commands", flush=True)
    report = audit_finite_forecast(
        domain, point_box(initial), target.required_receiving_branches
    )
    if any(r.unproven_minutes for r in report.receiving):
        raise ValueError("unproven receiving direction")
    return dict(
        scope="experimental_tariff_commands_on_service_events",
        service_sha256=sha256(raw).hexdigest(),
        donor_sha256=sha256(saved).hexdigest(),
        event_binding_sha256=sha256(linked).hexdigest(),
        source_sha256=source_digest(),
        script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
        frozen_revision=current["frozen_revision"],
        initial=current["initial"],
        request_sha256=current["request_sha256"],
        case_sha256=current["case_sha256"],
        forecast=dict(
            minutes=report.minutes,
            purchase=report.purchase_mwh.model_dump(),
            receiving=[asdict(r) for r in report.receiving],
        ),
        domain=domain.model_dump(mode="json"),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("service", "selection", "binding", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    result = build(args.service, args.selection, args.binding)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, ensure_ascii=False, allow_nan=False)
    print(result["forecast"], flush=True)
