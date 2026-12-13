# pyright: strict
"""Inspect paper coverage, prepare implemented cases, or run an explicit input."""

import argparse
import json
import sys
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from typing import get_args

from oilfield_energy.workflows.baseline_study.api import (
    experiment_catalog,
    paper_coverage,
    phase_one_catalog,
    resolve_preparation,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    Claim,
    PreparationRequest,
    Profile,
    ServiceFamily,
)


def _preparation_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("case", help="implemented case ID; inspect catalog first")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--profile", choices=get_args(Profile), default="full")
    parser.add_argument("--seed", type=int, default=10001)
    parser.add_argument(
        "--request-family", choices=get_args(ServiceFamily), default="positive"
    )
    parser.add_argument("--opposite", action="store_true")
    parser.add_argument("--second-minute", type=int)
    parser.add_argument(
        "--state-claims",
        action="store_true",
        help="E5 state-grid diagnostics; may be expensive",
    )


def _prepare(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    try:
        request = PreparationRequest(
            case_id=args.case,
            profile=args.profile,
            seed=args.seed,
            request_family=args.request_family,
            opposite=args.opposite,
            second_minute=args.second_minute,
            state_claims=args.state_claims,
        )
        spec = resolve_preparation(request)
    except ValueError as exc:
        parser.error(str(exc))
    if args.output is None:
        parser.error("--output required for input preparation")
    if args.output.exists():
        raise FileExistsError(args.output)

    # Load numerical adapters only for explicit preparation, never for inventory.
    from oilfield_energy.workflows.baseline_study.api import (
        compare_service_claims,
        service_state_frames,
    )

    from .adapters.experiment_inputs import prepare_recovery_scenario
    from .adapters.service_inputs import prepare_service_scenario

    start = perf_counter()
    if spec.experiment == "E5":
        recipe, study = prepare_service_scenario(
            request.request_family,
            request.seed,
            opposite=request.opposite,
            second_minute=request.second_minute,
            profile=request.profile,
        )
    else:
        recipe, study = prepare_recovery_scenario(spec, request.profile, request.seed)
    from .adapters.paper_comparison import prepare_comparison

    comparison = prepare_comparison(recipe, study, spec.case_id)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "scenario.json").write_text(
        spec.model_dump_json(indent=2), encoding="utf-8"
    )
    (args.output / "request.json").write_text(
        request.model_dump_json(indent=2), encoding="utf-8"
    )
    (args.output / "input.json").write_text(
        study.model_dump_json(indent=2), encoding="utf-8"
    )
    (args.output / "planner.json").write_text(
        recipe.model_dump_json(indent=2), encoding="utf-8"
    )
    (args.output / "comparison.json").write_text(
        comparison.model_dump_json(indent=2), encoding="utf-8"
    )
    if args.state_claims:
        frames = service_state_frames(study)
        claims = compare_service_claims(study, tuple(f for _, f in frames))
        (args.output / "state-claims.json").write_text(
            json.dumps(
                [
                    {"state_id": label, **c.model_dump(mode="json")}
                    for (label, _), c in zip(frames, claims, strict=True)
                ],
                indent=2,
            ),
            encoding="utf-8",
        )
    (args.output / "preparation.json").write_text(
        json.dumps(
            {
                "elapsed_seconds": perf_counter() - start,
                "includes": "case assembly, common terminal construction/check, explicit prefix generation, requested state-claim diagnostics",
                "input_sha256": sha256(study.model_dump_json().encode()).hexdigest(),
                "prefixes": len(study.prefixes),
                "formal_run_executed": False,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        f"Prepared {study.run_id}; {len(study.observations)} minutes; {len(study.prefixes)} prefixes. No experiment executed."
    )


def compatibility_main(argv: Sequence[str] | None = None) -> None:
    """Preserve the old preparation CLI and its E1-E4 catalog shape."""
    parser = argparse.ArgumentParser(
        description="Compatibility entry; use oilfield-experiments prepare or catalog."
    )
    _preparation_arguments(parser)
    args = parser.parse_args(argv)
    if args.case == "catalog":
        print(
            json.dumps(
                [c.model_dump(mode="json") for c in phase_one_catalog()],
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    _prepare(args, parser)


def main(argv: Sequence[str] | None = None) -> None:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] in {"summarize", "heatmap-figures"}:
        from .paper_summary import main as summary_main

        summary_main(arguments)
        return
    if arguments and arguments[0] == "assess":
        from .paper_assessment import main as assessment_main

        assessment_main(arguments[1:])
        return
    if arguments and arguments[0] in {
        "compute-matrix",
        "compute-prepare",
        "compute-metrics",
        "compute-paired",
        "compute-figures",
    }:
        from .paper_computation import main as computation_main

        computation_main(arguments)
        return
    if arguments and arguments[0] == "reference-compute":
        from .paper_reference_computation import main as reference_computation

        reference_computation(arguments[1:])
        return
    if arguments and arguments[0] == "compute-run":
        from .paper_realtime import main as computation_run

        computation_run(arguments[1:])
        return
    if arguments and arguments[0] in {"freeze-batch", "batch-run"}:
        from .paper_batch import main as batch_main

        batch_main(arguments)
        return
    if arguments and arguments[0] in {
        "l1-prepare",
        "l1-compare",
        "l1-replay",
        "l1-grid",
        "dlr-directional-cycle",
    }:
        from .paper_l1 import main as l1_main

        l1_main(arguments)
        return
    if arguments and arguments[0] == "trace-figures":
        from .paper_figures import main as figures_main

        figures_main(arguments[1:])
        return
    if arguments and arguments[0] in {"safcf-train", "safcf-validate", "safcf-run"}:
        from .safcf_experiments import main as safcf_main

        safcf_main(arguments)
        return
    if arguments and arguments[0] in {
        "matrix",
        "paper-prepare",
        "comparison",
        "reference",
        "metrics",
        "paired-metrics",
        "dlr-cycle",
        "dlr-ac",
        "refine-object",
        "async-run",
        "boundary-scan",
    }:
        if arguments[0] == "async-run":
            from .paper_realtime import main as realtime_main

            realtime_main(arguments[1:])
            return
        from .paper_experiments import main as paper_main

        paper_main(arguments)
        return
    if arguments and arguments[0] == "run":
        from .baseline_study import main as run_main

        run_main(arguments[1:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser(
        "catalog", help="list implemented cases only; no numerical preparation"
    )
    for command in (
        "summarize",
        "heatmap-figures",
        "assess",
        "compute-run",
        "compute-matrix",
        "compute-prepare",
        "compute-metrics",
        "compute-paired",
        "compute-figures",
        "reference-compute",
        "freeze-batch",
        "batch-run",
        "trace-figures",
        "l1-prepare",
        "l1-compare",
        "l1-replay",
        "l1-grid",
        "dlr-directional-cycle",
        "safcf-train",
        "safcf-validate",
        "safcf-run",
        "matrix",
        "paper-prepare",
        "comparison",
        "reference",
        "metrics",
        "paired-metrics",
        "dlr-cycle",
        "dlr-ac",
        "refine-object",
        "async-run",
        "boundary-scan",
    ):
        actions.add_parser(
            command, help="extended paper capability; use command --help"
        )
    coverage = actions.add_parser(
        "coverage",
        help="final requirements and implementation gaps; not an acceptance result",
    )
    coverage.add_argument(
        "--claim", action="append", choices=get_args(Claim), default=[]
    )
    preparation = actions.add_parser(
        "prepare", help="prepare one implemented case; no controller execution"
    )
    _preparation_arguments(preparation)
    actions.add_parser(
        "run", help="run an explicit input using the existing baseline runner"
    )
    args = parser.parse_args(arguments)
    if args.action == "catalog":
        print(
            json.dumps(
                [c.model_dump(mode="json") for c in experiment_catalog()],
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.action == "coverage":
        claims: tuple[Claim, ...] = tuple(args.claim)
        try:
            report = paper_coverage(claims)
        except ValueError as exc:
            parser.error(str(exc))
        print(report.model_dump_json(indent=2))
    else:
        _prepare(args, preparation)
