"""Verify a counterfactual donor schedule separately from the service-selected plan."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from .compare_native_day import compare


def digest(raw):
    return sha256(raw).hexdigest()


def schedule_binding(inputs):
    service, donor, plan, evidence, prior = (
        json.loads(inputs[k]) for k in ("service", "donor", "plan", "events", "prior")
    )
    if (
        plan["scope"] != "experimental_tariff_commands_on_service_events"
        or evidence["scope"] != "ordinary_service_and_independent_event_selection"
        or plan["event_binding_sha256"] != digest(inputs["events"])
        or plan["service_sha256"] != digest(inputs["service"])
        or plan["donor_sha256"] != digest(inputs["donor"])
        or evidence["sha256"]["archived_plan"] != digest(inputs["service"])
        or evidence["selector_source_sha256"] != plan["source_sha256"]
        or any(prior["sha256"][k] != evidence["sha256"][k] for k in ("case", "request"))
        or prior["required_receiving_branches"]
        != evidence["required_receiving_branches"]
        or prior["identical_storage_tasks"] != evidence["identical_storage_tasks"]
        or plan["initial"] != service["initial"]
        or donor["initial"] != service["initial"]
        or not plan["frozen_revision"]
        == service["frozen_revision"]
        == donor["frozen_revision"]
    ):
        raise ValueError("unmatched input, event definition or donor plan")
    from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

    current = UnifiedDomain.model_validate(service["domain"])
    trial = UnifiedDomain.model_validate(plan["domain"])
    original = UnifiedDomain.model_validate(donor["domain"])
    schedule = original.finite_backup
    expected = current.finite_backup.model_copy(
        update={
            "commands": schedule.commands,
            "source": schedule.source,
            "purchase_comparison": None,
        }
    )
    if (
        trial != current.model_copy(update={"finite_backup": expected})
        or plan["forecast"]["minutes"] != len(schedule.commands)
        or any(r["unproven_minutes"] for r in plan["forecast"]["receiving"])
        or sorted(r["branch_index"] for r in plan["forecast"]["receiving"])
        != sorted(evidence["required_receiving_branches"])
    ):
        raise ValueError("unverified change outside the donor commands")
    return dict(
        scope="donor_commands_with_service_events",
        sha256=dict(
            case=plan["case_sha256"],
            request=plan["request_sha256"],
            archived_plan=digest(inputs["plan"]),
        ),
        selector_source_sha256=plan["source_sha256"],
        identical_commands=len(schedule.commands),
        identical_storage_tasks=evidence["identical_storage_tasks"],
        required_receiving_branches=evidence["required_receiving_branches"],
        event_ids=evidence["event_ids"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    names = (
        "baseline",
        "prior",
        "events",
        "service",
        "donor",
        "plan",
        "execution",
        "audit",
    )
    for name in ("folder", *names, "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    raw = {k: getattr(args, k).read_bytes() for k in names}
    binding = schedule_binding(raw)
    audit = json.loads(raw["audit"])
    events = binding["event_ids"]
    completed = audit["completed_energy_tasks_mwh"]
    baseline = json.loads(raw["baseline"])
    if (
        baseline["selector_binding_sha256"] != digest(raw["prior"])
        or set(events.values()) != completed.keys()
        or any(
            completed[task] != audit["last_state"]["storage_energy_mwh"][key]
            for key, task in events.items()
        )
    ):
        raise ValueError("incomplete or inconsistent terminal event evidence")
    report = compare(
        args.folder, baseline, binding, json.loads(raw["execution"]), audit
    )
    report.update(
        scope="matched_experimental_tariff_candidate_not_ordinary_selection",
        sha256={k: digest(data) for k, data in raw.items()},
        scripts={
            name: digest(Path(__file__).with_name(name + ".py").read_bytes())
            for name in ("compare_native_day", "compare_tariff_events")
        },
    )
    with args.output.open("x", encoding="utf8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
