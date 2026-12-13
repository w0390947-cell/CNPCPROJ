"""Owned quality benchmark for R1 and same-model ADMM at an explicit scale."""

import argparse
import json
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from time import perf_counter, sleep

from oilfield_energy.workflows.baseline_study.contracts import ConvexReferenceResult

from .adapters.baseline_planner_contracts import PackagedStudyRecipe
from .adapters.paper_decision_worker import OwnedDecisionWorker
from .adapters.reference_computation import ReferenceWork
from .adapters.source_snapshot import source_digest


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipe", type=Path)
    parser.add_argument(
        "--launch-mode",
        choices=("cold_process", "resident_cold", "resident_warm"),
        default="cold_process",
    )
    parser.add_argument("--repetitions", type=int, default=2)
    parser.add_argument("--seconds", type=float, default=3600)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.repetitions < 2:
        raise ValueError("at least two repetitions required to exercise reuse")
    ReferenceWork(job_id=0, seconds=args.seconds)
    recipe = PackagedStudyRecipe.model_validate_json(args.recipe.read_bytes())
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "recipe.json").write_text(
        recipe.model_dump_json(indent=2), encoding="utf-8"
    )
    source = source_digest()
    worker = OwnedDecisionWorker(
        args.output / "workers", recipe, args.launch_mode, task_kind="reference"
    )
    startup = worker.initialize(3600)
    rows: list[dict[str, object]] = []
    try:
        for number in range(args.repetitions):
            job = ReferenceWork(job_id=number, seconds=args.seconds)
            started = perf_counter()
            worker.start_payload(number, job.model_dump_json(), job.seconds)
            result = None
            status, reason = "completed", ""
            try:
                while result is None:
                    result = worker.poll_with(ConvexReferenceResult.model_validate_json)
                    if result is None:
                        sleep(0.01)
                worker.finish()
            except (RuntimeError, TimeoutError) as exc:
                worker.stop()
                status = "timeout" if isinstance(exc, TimeoutError) else "worker_failed"
                reason = str(exc)
            rows.append(
                {
                    "job_id": number,
                    "status": status,
                    "reason": reason,
                    "end_to_end_seconds": perf_counter() - started,
                    "reference": result.model_dump(mode="json") if result else None,
                }
            )
    finally:
        worker.stop()
    (args.output / "result.json").write_text(
        json.dumps(
            {
                "version": "reference-computation-v1",
                "source_sha256": source,
                "source_unchanged": source == source_digest(),
                "launch_mode": args.launch_mode,
                "resident_initialization_seconds": startup,
                "region_copies": recipe.region_copies,
                "whole_pair_budget_seconds": args.seconds,
                "jobs": rows,
                "scope": "Repeated fixed-input R1/ADMM quality benchmark; repetitions are not independent disturbance seeds. No control or online deadline superiority claim.",
                "publication_ready": False,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    files = {
        p.relative_to(args.output).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in args.output.rglob("*")
        if p.is_file()
    }
    (args.output / "manifest.json").write_text(
        json.dumps({"files_sha256": files}, indent=2), encoding="utf-8"
    )
