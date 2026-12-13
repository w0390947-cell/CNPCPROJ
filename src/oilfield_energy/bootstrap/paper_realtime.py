"""Compose explicit asynchronous paper simulations and archive their evidence."""

import argparse
import json
import platform
from collections.abc import Sequence
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.runtime.parallel import run_single_threaded
from oilfield_energy.runtime.process_usage import own_process_usage
from oilfield_energy.workflows.baseline_study.api import LibraryController
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    Frame,
    Method,
    StudyInput,
)
from oilfield_energy.workflows.paper_realtime.api import (
    replay_asynchronous,
    run_asynchronous,
)
from oilfield_energy.workflows.paper_realtime.contracts import AsyncSettings

from .adapters.baseline_inputs import recipe_case
from .adapters.baseline_optimizer import select_library
from .adapters.baseline_planner import candidate_for_study
from .adapters.baseline_planner_contracts import PackagedStudyRecipe
from .adapters.paper_decision_worker import OwnedDecisionWorker, WallClock
from .adapters.source_snapshot import source_digest


def main(argv: Sequence[str]) -> None:
    composition_started = perf_counter()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--planner-recipe", type=Path)
    parser.add_argument("--settings", type=Path)
    parser.add_argument(
        "--method",
        choices=("P-common", "B1-common", "B2-common", "B3-common"),
        default="P-common",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    study = StudyInput.model_validate_json(args.input.read_text(encoding="utf-8"))
    recipe = (
        PackagedStudyRecipe.model_validate_json(
            args.planner_recipe.read_text(encoding="utf-8")
        )
        if args.planner_recipe
        else None
    )
    settings = (
        AsyncSettings.model_validate_json(args.settings.read_text(encoding="utf-8"))
        if args.settings
        else AsyncSettings()
    )
    if recipe:
        candidate_for_study(recipe_case(recipe), recipe.planner, study)
    elif study.candidate_configuration_sha256:
        raise ValueError("production study requires its frozen planner recipe")
    method: Method = args.method

    def unused(frame: Frame, seconds: float) -> CandidateProposal:
        raise RuntimeError("parent never computes economic candidates")

    controller = LibraryController(study, method, select_library, unused)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "input.json").write_text(
        study.model_dump_json(indent=2), encoding="utf-8"
    )
    (args.output / "environment.json").write_text(
        json.dumps(
            {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "source_sha256": source_digest(),
                "settings": settings.model_dump(mode="json"),
                "planner_recipe": recipe.model_dump(mode="json") if recipe else None,
                "input_sha256": sha256(study.model_dump_json().encode()).hexdigest(),
                "scope": "wall-paced logical minute simulation; no hardware hard-real-time claim",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    worker = OwnedDecisionWorker(args.output / "workers", recipe, settings.launch_mode)
    composition_seconds = perf_counter() - composition_started
    try:
        startup_seconds = worker.initialize(
            study.settings.initialization_budget_seconds
        )
        result = run_single_threaded(
            lambda: run_asynchronous(study, controller, worker, WallClock(), settings)
        )
    finally:
        # Resident preload precedes workflow validation/initialization. Even a
        # failure before its physical loop must release this owned process.
        worker.stop()
    usages: list[dict[str, object]] = []
    for record in result.decisions:
        resource_file = args.output / "workers" / str(record.job_id) / "resources.json"
        progress_file = resource_file.parent / "progress.json"
        usages.append(
            {
                "job_id": record.job_id,
                "status": record.status,
                "last_worker_progress": json.loads(progress_file.read_bytes())
                if progress_file.exists()
                else None,
                "resource_usage": json.loads(resource_file.read_text(encoding="utf-8"))
                if resource_file.exists()
                else None,
            }
        )
    (args.output / "resources.json").write_text(
        json.dumps(
            {
                "parent": asdict(own_process_usage()),
                "resident_initialization_seconds": startup_seconds,
                "composition_seconds": composition_seconds,
                "launch_mode": settings.launch_mode,
                "workers": usages,
                "scope": "per-process lifetime peaks, not a simultaneous process-tree peak; missing killed-worker measurements remain null",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (args.output / "trajectory.json").write_text(
        result.trajectory.model_dump_json(), encoding="utf-8"
    )
    (args.output / "result.json").write_text(
        result.model_dump_json(), encoding="utf-8"
    )
    verified = replay_asynchronous(
        study, result, LibraryController(study, method, select_library, unused)
    )
    recorded_source = json.loads(
        (args.output / "environment.json").read_text(encoding="utf-8")
    )["source_sha256"]
    final_source = source_digest()
    (args.output / "verification.json").write_text(
        json.dumps(
            {
                "replayed_steps": verified,
                "timing_valid": result.timing_valid,
                "final_source_sha256": final_source,
                "frozen_source_unchanged": final_source == recorded_source,
                "frozen_timing_evidence": result.timing_valid
                and final_source == recorded_source,
            }
        ),
        encoding="utf-8",
    )
    print(
        f"Recorded {len(result.trajectory.steps)} {settings.execution_mode} object minutes; timing_valid={result.timing_valid}; publication_ready=False"
    )
