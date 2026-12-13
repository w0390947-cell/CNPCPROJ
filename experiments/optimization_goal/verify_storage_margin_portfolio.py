"""Run the ordinary feeder storage selection from a frozen preflight handoff."""

import argparse
import json
from collections.abc import Mapping
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import FeederActiveHorizon, FeederActivePlan, FeederActiveSettings
from oilfield_energy.modules.dispatch.highs import solve_feeder_active_plan, solve_feeder_redispatch, solve_linear_dispatch
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceState
from oilfield_energy.workflows.single_execution.api import audit_finite_forecast, prefer_feeder_active_backup
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("handoff", type=Path)
    parser.add_argument("summary", type=Path)
    args = parser.parse_args()
    plan_file = args.summary.with_suffix(".plan.json")
    for path in (args.summary, plan_file):
        if path.exists():
            raise FileExistsError(path)

    raw = args.handoff.read_bytes()
    frozen = json.loads(raw)
    handoff = frozen["handoff"]
    domain = UnifiedDomain.model_validate(handoff["domain"])
    initial = MultiDeviceState.model_validate(handoff["initial"])
    terminal: dict[str, float] = handoff["storage_terminal_targets_mwh"]
    reference = domain.finite_backup
    if reference is None or not reference.required_receiving_branches or not terminal:
        parser.error("requires a finite reference with scoped receiving and terminal storage targets")
    source = source_digest()
    trials = []

    def solve_active(
        horizon: FeederActiveHorizon, state: MultiDeviceState, targets: Mapping[str, float], settings: FeederActiveSettings,
    ) -> dict[int, FeederActivePlan]:
        started = perf_counter()
        print(f"Started storage planning at {settings.storage_margin_mwh:g} MWh margin", flush=True)
        try:
            return solve_feeder_active_plan(horizon, state, targets, settings)
        finally:
            trials.append({"margin_mwh": settings.storage_margin_mwh, "seconds": perf_counter() - started})

    candidate = prefer_feeder_active_backup(
        domain, initial, terminal, solve_active, solve_linear_dispatch, solve_redispatch=solve_feeder_redispatch,
    )
    selected = candidate.finite_backup
    if (
        selected is None or selected.checkpoints != reference.checkpoints
        or selected.required_receiving_branches != reference.required_receiving_branches
        or candidate.energy_tasks != domain.energy_tasks or candidate.devices != domain.devices
        or candidate.network != domain.network
    ):
        raise ValueError("selection changed the declared physical or task scope")
    audited = audit_finite_forecast(candidate, point_box(initial), selected.required_receiving_branches)
    if any(branch.unproven_minutes for branch in audited.receiving):
        raise ValueError("selection lacks certified receiving coverage")
    if source_digest() != source:
        raise ValueError("source changed during the verification")
    encoded = json.dumps({
        "source_sha256": source, "frozen_revision": frozen["study_revision"],
        "handoff_sha256": sha256(raw).hexdigest(), "domain": candidate.model_dump(mode="json"),
        "initial": initial.model_dump(mode="json"),
    }, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf8")
    with plan_file.open("xb") as target:
        target.write(encoded)
    comparison = selected.purchase_comparison
    report = {
        "scope": "ordinary_feeder_storage_selection_on_certified_handoff", "source_sha256": source,
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(), "input_sha256": sha256(raw).hexdigest(),
        "selected_plan_sha256": sha256(encoded).hexdigest(), "trials": trials, "minutes": audited.minutes,
        "comparison": comparison.model_dump() if comparison else None,
        "receiving": [asdict(branch) for branch in audited.receiving],
    }
    with args.summary.open("x", encoding="utf8") as target:
        json.dump(report, target, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
