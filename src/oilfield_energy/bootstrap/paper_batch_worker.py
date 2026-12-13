"""Compose one frozen case; numerical and scientific rules stay in workflows."""

import argparse
from collections.abc import Sequence
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from oilfield_energy.runtime.parallel import run_single_threaded
from oilfield_energy.runtime.process_usage import own_process_usage
from oilfield_energy.workflows.baseline_study.api import evaluate_run
from oilfield_energy.workflows.baseline_study.contracts import StudyInput, StudyResult
from oilfield_energy.workflows.paper_realtime.contracts import AsyncRunResult

from .adapters.paper_batch_contracts import BatchWorkerRequest, FrozenBatch
from .adapters.paper_bundle import bundle_path, verify_bundle, write_json
from .baseline_study import main as quality_main
from .paper_realtime import main as asynchronous_main


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    request = BatchWorkerRequest.model_validate_json(args.request.read_bytes())
    bundle = Path(request.bundle)
    frozen = FrozenBatch.model_validate_json((bundle / "manifest.json").read_bytes())
    verify_bundle(bundle, frozen)
    if sha256(frozen.model_dump_json().encode()).hexdigest() != request.manifest_sha256:
        raise ValueError("owned worker received a changed batch manifest")
    case = frozen.request.cases[request.index]
    arguments = [str(bundle_path(bundle, case.input)), "--output", str(args.output)]
    if case.planner_recipe is not None:
        arguments += ["--planner-recipe", str(bundle_path(bundle, case.planner_recipe))]
    if case.mode == "quality":
        arguments += ["--methods", case.method]
        if case.independent_object is not None:
            arguments += [
                "--independent-object",
                str(bundle_path(bundle, case.independent_object)),
            ]
        if case.withdraw_on_domain_exit:
            arguments += ["--withdraw-on-domain-exit"]
        run_single_threaded(lambda: quality_main(arguments))
        result = StudyResult.model_validate_json(
            (args.output / f"{case.method}.json").read_bytes()
        )
    else:
        arguments += ["--method", case.method]
        if case.async_settings is not None:
            arguments += ["--settings", str(bundle_path(bundle, case.async_settings))]
        run_single_threaded(lambda: asynchronous_main(arguments))
        result = AsyncRunResult.model_validate_json(
            (args.output / "result.json").read_bytes()
        ).trajectory
    study = StudyInput.model_validate_json((args.output / "input.json").read_bytes())
    evaluation = evaluate_run(study, result)
    verify_bundle(bundle, frozen)
    write_json(
        args.output / "case-completion.json",
        {
            "all_obligations_and_physics_certified": evaluation.all_obligations_and_physics_certified,
            "resource_usage": asdict(own_process_usage()),
            "numerical_threads": 1,
            "cold_process": True,
            "source_and_environment_unchanged": True,
            "publication_ready": False,
        },
    )
