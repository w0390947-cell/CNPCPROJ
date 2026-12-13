"""Freeze prepared inputs or explicitly execute a source-bound serial batch."""

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.runtime.worker_process import stop_owned_worker
from oilfield_energy.workflows.study_execution.adapters.local_archive import (
    LocalStudyArchive,
)
from oilfield_energy.workflows.study_execution.api import execute_batch
from oilfield_energy.workflows.study_execution.contracts import StudyResult, StudyRun

from .adapters.paper_batch_contracts import BatchWorkerRequest, FrozenBatch
from .adapters.paper_bundle import (
    freeze_bundle,
    result_inventory,
    verify_bundle,
    write_json,
)


@dataclass(frozen=True)
class _Job:
    bundle: Path
    index: int
    output: Path


def run_bundle(bundle: Path, output: Path) -> bool:
    frozen = FrozenBatch.model_validate_json((bundle / "manifest.json").read_bytes())
    verify_bundle(bundle, frozen)

    # The generic study workflow owns ordering, failure retention and publication.
    # Each numerical case receives a new owned interpreter with its own log.
    def run(job: _Job) -> StudyResult[bool]:
        verify_bundle(bundle, frozen)
        request = job.output / "worker-request.json"
        write_json(
            request,
            BatchWorkerRequest(
                bundle=str(job.bundle.resolve()),
                index=job.index,
                manifest_sha256=sha256(frozen.model_dump_json().encode()).hexdigest(),
            ).model_dump(mode="json"),
        )
        started = perf_counter()
        with (job.output / "worker.log").open("wb") as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "oilfield_energy.entrypoints.paper_batch_worker",
                    str(request),
                    "--output",
                    str(job.output / "execution"),
                    "--managed",
                ],
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            try:
                code = process.wait()
            finally:
                if process.poll() is None:
                    stop_owned_worker(process)
                if process.stdin is not None:
                    process.stdin.close()
        # study.json belongs to execute_study and is still "running" here.
        # Its final publication is bound by the batch's archive-index instead.
        inventory = {
            name: digest
            for name, digest in result_inventory(job.output).items()
            if name != "study.json"
        }
        receipt = {
            "version": "paper-batch-case-receipt-v1",
            "label": frozen.request.cases[job.index].label,
            "exit_code": code,
            "elapsed_seconds": perf_counter() - started,
            "files_sha256": inventory,
        }
        if code != 0:
            write_json(job.output / "failed-files.json", receipt)
            raise RuntimeError(
                f"owned batch case exited {code}; preserved worker.log and files"
            )
        verify_bundle(bundle, frozen)
        completion = json.loads(
            (job.output / "execution" / "case-completion.json").read_text(
                encoding="utf-8"
            )
        )
        certified = completion["all_obligations_and_physics_certified"] is True
        return StudyResult(
            value=certified,
            certified=certified,
            documents={"receipt.json": json.dumps(receipt)},
        )

    runs = tuple(
        StudyRun(
            request=_Job(bundle, index, output / f"{index:04d}"),
            request_json=case.model_dump_json(),
        )
        for index, case in enumerate(frozen.request.cases)
    )
    # Keep a reconstructible copy of the immutable bundle identity beside results.
    # execute_batch exclusively creates output; do not pre-create that directory.
    all_certified = execute_batch(runs, run, LocalStudyArchive(output))
    write_json(output / "bundle-manifest.json", frozen.model_dump(mode="json"))
    write_json(
        output / "archive-index.json",
        {
            "version": "paper-batch-archive-index-v1",
            "files_sha256": result_inventory(output),
            "all_certified": all_certified,
            "publication_ready": False,
        },
    )
    return all_certified


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    freeze = actions.add_parser("freeze-batch")
    freeze.add_argument("request", type=Path)
    freeze.add_argument("--wheel", type=Path, required=True)
    freeze.add_argument("--output", type=Path, required=True)
    run = actions.add_parser("batch-run")
    run.add_argument("bundle", type=Path)
    run.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "freeze-batch":
        frozen = freeze_bundle(args.request, args.wheel, args.output)
        print(f"Frozen {len(frozen.request.cases)} cases; no experiment executed.")
    else:
        certified = run_bundle(args.bundle, args.output)
        print(
            f"Batch archived, including all failures; all_certified={certified}; publication_ready=False"
        )
