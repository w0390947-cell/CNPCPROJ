"""Offline JSON experiment composition, separate from production simulation."""

import argparse
import json
import platform
from collections.abc import Sequence
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

from oilfield_energy.modules.resources.contracts import ValidationObjectSettings
from oilfield_energy.workflows.baseline_study.api import (
    IndependentObject,
    adverse_proposal,
    audit_library,
    evaluate_run,
    replay_study,
    run_study,
    single_storage_states,
    storage_prefix_grid,
    temporal_prefixes,
    verify_common_strength,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    Frame,
    Method,
    StudyInput,
    StudyResult,
)

from .adapters.baseline_inputs import recipe_case
from .adapters.baseline_optimizer import select_library
from .adapters.baseline_planner import candidate_for_study
from .adapters.baseline_planner_contracts import PackagedStudyRecipe


def _write_result(path: Path, result: StudyResult) -> None:
    """Publish the compact archive without materializing every interval as one string."""
    fields = list(StudyResult.model_fields)
    split = fields.index("steps")
    partial = path.with_suffix(".partial")
    with partial.open("x", encoding="utf-8") as stream:
        stream.write(result.model_dump_json(include=set(fields[:split]))[:-1])
        stream.write(',"steps":[')
        for index, row in enumerate(result.steps):
            if index:
                stream.write(",")
            stream.write(row.model_dump_json())
        stream.write("],")
        stream.write(result.model_dump_json(include=set(fields[split + 1 :]))[1:])
    partial.replace(path)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--methods",
        nargs="+",
        choices=["P-common", "B1-common", "B2-common", "B3-common"],
        default=["P-common", "B1-common", "B2-common", "B3-common"],
    )
    parser.add_argument("--unavailable-minutes", nargs="*", type=int, default=[])
    parser.add_argument("--planner-recipe", type=Path)
    parser.add_argument(
        "--independent-object",
        type=Path,
        help="E7 numerical object settings JSON; actual states feed back to the controller",
    )
    parser.add_argument(
        "--withdraw-on-domain-exit",
        action="store_true",
        help="latch common emergency at the first observed departure from the previously adopted tube; requires independent recovery/economic object",
    )
    parser.add_argument(
        "--audit-library-only",
        action="store_true",
        help="audit frozen explicit prefixes at the initial state; no controller run",
    )
    parser.add_argument("--audit-budget-seconds", type=float, default=120)
    parser.add_argument("--verify-strength-only", action="store_true")
    parser.add_argument(
        "--adverse-candidate",
        action="store_true",
        help="common-state E4 diagnostic; use with --verify-strength-only",
    )
    parser.add_argument(
        "--common-frame",
        type=Path,
        help="explicit observed common state for library/strength checks",
    )
    args = parser.parse_args(argv)
    if args.withdraw_on_domain_exit and not args.independent_object:
        parser.error("--withdraw-on-domain-exit requires --independent-object")
    if args.audit_library_only and args.verify_strength_only:
        parser.error("choose library audit or strength verification")
    if args.adverse_candidate and not args.verify_strength_only:
        parser.error("--adverse-candidate requires --verify-strength-only")
    if args.independent_object and (
        args.audit_library_only or args.verify_strength_only
    ):
        parser.error("independent object requires a closed-loop run")
    independent = (
        ValidationObjectSettings.model_validate_json(
            args.independent_object.read_text(encoding="utf-8")
        )
        if args.independent_object
        else None
    )
    if len(set(args.methods)) != len(args.methods):
        raise ValueError("method names must be unique within a paired run")
    if args.input.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("study input exceeds 128 MiB")
    study = StudyInput.model_validate_json(args.input.read_text(encoding="utf-8"))
    recipe = None
    if args.planner_recipe is not None:
        if args.planner_recipe.stat().st_size > 1_048_576:
            raise ValueError("planner recipe exceeds 1 MiB")
        recipe = PackagedStudyRecipe.model_validate_json(
            args.planner_recipe.read_text(encoding="utf-8")
        )
        candidate_for_study(recipe_case(recipe), recipe.planner, study)
        if recipe.library_grid is not None:
            expected, _ = storage_prefix_grid(study.domain, None, recipe.library_grid)
            if study.prefixes != expected:
                raise ValueError("frozen prefixes differ from declared library grid")
        if recipe.temporal_family is not None and study.prefixes != temporal_prefixes(
            study.domain,
            recipe.temporal_family,
            storage_strategy=recipe.storage_prefix_strategy,
        ):
            raise ValueError("frozen prefixes differ from declared temporal family")
    elif study.candidate_configuration_sha256:
        raise ValueError(
            "this input requires its planner recipe; refusing fixture substitution"
        )
    else:
        study = study.model_copy(
            update={
                "candidate_source": "CLI first-prefix proposal; not production hierarchy"
            }
        )
    source_root = Path(__file__).resolve().parents[1]
    source_manifest = {
        str(p.relative_to(source_root)).replace("\\", "/"): sha256(
            p.read_bytes()
        ).hexdigest()
        for p in sorted(source_root.rglob("*.py"))
    }
    args.output.mkdir(parents=True, exist_ok=False)

    # This CLI candidate is explicitly a supplied first-prefix proposal. Production
    # hierarchy is not silently replaced or claimed to have run.
    def candidate(frame: Frame, seconds: float) -> CandidateProposal:
        return CandidateProposal(
            commands=study.prefixes[0][0] if study.prefixes[0] else study.terminal,
            source="explicit-first-prefix",
            frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
        )

    (args.output / "input.json").write_text(
        study.model_dump_json(indent=2), encoding="utf-8"
    )
    (args.output / "environment.json").write_text(
        json.dumps(
            {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "versions": {
                    p: version(p)
                    for p in ("pyscipopt", "cvxpy", "numpy", "scipy", "pydantic")
                },
                "candidate": study.candidate_source,
                "withdraw_on_domain_exit": args.withdraw_on_domain_exit,
                "independent_object": independent.model_dump(mode="json")
                if independent
                else None,
                "planner_recipe": recipe.model_dump(mode="json")
                if recipe is not None
                else None,
                "source_sha256": sha256(
                    json.dumps(source_manifest, sort_keys=True).encode()
                ).hexdigest(),
                "source_files": source_manifest,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if args.audit_library_only or args.verify_strength_only:
        frame = Frame(
            minute=0,
            states=single_storage_states(study.domain),
            observed=study.observations[0],
            tasks=tuple(t for t in study.tasks if t.released_minute == 0),
        )
        if args.common_frame is not None:
            frame = Frame.model_validate_json(
                args.common_frame.read_text(encoding="utf-8")
            )
        if args.verify_strength_only:
            provider = (
                candidate_for_study(recipe_case(recipe), recipe.planner, study)
                if recipe is not None
                else candidate
            )
            start = perf_counter()
            proposal = (
                adverse_proposal(study, frame, args.audit_budget_seconds)
                if args.adverse_candidate
                else provider(frame, args.audit_budget_seconds)
            )
            elapsed = perf_counter() - start
            report = verify_common_strength(
                study,
                frame,
                proposal,
                select_library,
                seconds=args.audit_budget_seconds,
            )
            report = report.model_copy(update={"candidate_generation_seconds": elapsed})
            filename = "strength.json"
        else:
            report = audit_library(study, frame, seconds=args.audit_budget_seconds)
            filename = "library-audit.json"
        (args.output / filename).write_text(
            report.model_dump_json(indent=2), encoding="utf-8"
        )
        print(f"Saved {filename}; no control experiment executed.")
        return
    for method in args.methods:
        name: Method = method
        result = run_study(
            study,
            name,
            select_library,
            candidate_for_study(recipe_case(recipe), recipe.planner, study)
            if recipe is not None
            else candidate,
            unavailable_minutes=frozenset(args.unavailable_minutes),
            object_executor=IndependentObject(independent) if independent else None,
            withdraw_on_domain_exit=args.withdraw_on_domain_exit,
        )
        _write_result(args.output / f"{name}.json", result)
        replay_study(
            study,
            result,
            object_executor=IndependentObject(independent) if independent else None,
            withdraw_on_domain_exit=args.withdraw_on_domain_exit,
        )
        (args.output / f"{name}.evaluation.json").write_text(
            evaluate_run(study, result).model_dump_json(indent=2), encoding="utf-8"
        )
        print(
            f"{name}: {len(result.steps)} object steps; publication_ready=False",
            flush=True,
        )
