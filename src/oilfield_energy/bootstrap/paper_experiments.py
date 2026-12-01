"""Composition and serialization for extended paper capabilities."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from time import perf_counter

from oilfield_energy.workflows.baseline_study.api import (
    paired_paper_metrics,
    paper_ablation_matrix,
    paper_budget_matrix,
    paper_independent_objects,
    paper_main_cases,
    paper_recovery_matrix,
    paper_run_metrics,
    paper_service_matrix,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    PaperPreparation,
    StudyComparison,
    StudyInput,
    StudyResult,
)


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    matrix = actions.add_parser("matrix")
    matrix.add_argument(
        "family",
        choices=(
            "main",
            "recovery-grid",
            "services",
            "ablations",
            "independent-objects",
            "budget-discard",
        ),
    )
    matrix.add_argument("--seed", type=int, default=10001)
    matrix.add_argument("--output", type=Path, required=True)
    prepare = actions.add_parser("paper-prepare")
    prepare.add_argument("request", type=Path)
    prepare.add_argument("--output", type=Path, required=True)
    comparison = actions.add_parser("comparison")
    comparison.add_argument("input", type=Path)
    comparison.add_argument("recipe", type=Path)
    comparison.add_argument("--case-id", required=True)
    comparison.add_argument("--output", type=Path, required=True)
    reference = actions.add_parser("reference")
    reference.add_argument("recipe", type=Path)
    reference.add_argument("--output", type=Path, required=True)
    reference.add_argument("--seconds", type=float, default=3600)
    reference.add_argument("--admm-iterations", type=int, default=None)
    reference.add_argument("--relative-gap-tolerance", type=float, default=1e-8)
    reference.add_argument(
        "--compare-admm",
        action="store_true",
        help="also solve the exact same input with ADMM and record its separate elapsed time",
    )
    metrics = actions.add_parser("metrics")
    metrics.add_argument("input", type=Path)
    metrics.add_argument("result", type=Path)
    metrics.add_argument(
        "--inventory-value",
        type=float,
        required=True,
        help="CNY per stored MWh, explicitly chosen and shared by compared methods",
    )
    metrics.add_argument("--output", type=Path, required=True)
    metrics.add_argument(
        "--assessment",
        type=Path,
        help="full-observation assessment produced by assess; emits v4 metrics",
    )
    metrics.add_argument(
        "--comparison", type=Path, help="prepared comparison.json for ablation pairing"
    )
    paired = actions.add_parser("paired-metrics")
    paired.add_argument("left", type=Path, help="JSONL, one complete run metric per line")
    paired.add_argument("right", type=Path)
    paired.add_argument("--seed", type=int, required=True)
    paired.add_argument("--draws", type=int, default=10000)
    paired.add_argument("--output", type=Path, required=True)
    dlr = actions.add_parser("dlr-cycle")
    dlr.add_argument("request", type=Path)
    dlr.add_argument("--output", type=Path, required=True)
    dlr_ac = actions.add_parser("dlr-ac")
    dlr_ac.add_argument("input", type=Path)
    dlr_ac.add_argument("request", type=Path)
    dlr_ac.add_argument("--output", type=Path, required=True)
    refinement = actions.add_parser("refine-object")
    refinement.add_argument("input", type=Path)
    refinement.add_argument("result", type=Path)
    refinement.add_argument("object", type=Path)
    refinement.add_argument("--output", type=Path, required=True)
    boundary = actions.add_parser("boundary-scan")
    boundary.add_argument("input", type=Path)
    boundary.add_argument("frame", type=Path)
    boundary.add_argument("scan", type=Path)
    boundary.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        raise FileExistsError(args.output)
    if args.action == "comparison":
        from .adapters.baseline_planner_contracts import PackagedStudyRecipe
        from .adapters.paper_comparison import prepare_comparison

        record = prepare_comparison(
            PackagedStudyRecipe.model_validate_json(args.recipe.read_bytes()),
            StudyInput.model_validate_json(args.input.read_bytes()),
            args.case_id,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(record.model_dump_json(indent=2))
        print("Saved verified comparison provenance; original input and result unchanged.")
        return
    if args.action == "dlr-ac":
        from oilfield_energy.workflows.literature_service.api import (
            replay_dlr_ac,
            run_dlr_ac,
        )
        from oilfield_energy.workflows.literature_service.contracts import DLRACRequest

        from .adapters.source_snapshot import source_digest

        study_l1 = StudyInput.model_validate_json(args.input.read_text(encoding="utf-8"))
        request_l1 = DLRACRequest.model_validate_json(args.request.read_text(encoding="utf-8"))
        before_source = source_digest()
        result_l1 = run_dlr_ac(study_l1, request_l1)
        replayed_l1 = replay_dlr_ac(study_l1, result_l1)
        after_source = source_digest()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(
                {
                    "version": "dlr-ac-artifact-v2",
                    "input": study_l1.model_dump(mode="json"),
                    "result": result_l1.model_dump(mode="json"),
                    "source_sha256": before_source,
                    "source_unchanged": before_source == after_source,
                    "replayed_steps": replayed_l1,
                },
                stream,
                indent=2,
                allow_nan=False,
            )
        print(
            f"DLR AC adaptation: endpoint tracking={result_l1.complete_endpoint_tracking}, returned={result_l1.returned_at_end}; not the original DLR guarantee."
        )
        return
    if args.action == "boundary-scan":
        from oilfield_energy.workflows.baseline_study.api import scan_network_boundary
        from oilfield_energy.workflows.baseline_study.contracts import (
            Frame,
            NetworkBoundaryScan,
        )

        from .adapters.source_snapshot import source_digest

        report = scan_network_boundary(
            StudyInput.model_validate_json(args.input.read_text(encoding="utf-8")),
            Frame.model_validate_json(args.frame.read_text(encoding="utf-8")),
            NetworkBoundaryScan.model_validate_json(args.scan.read_text(encoding="utf-8")),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(
                {
                    "version": "boundary-scan-artifact-v1",
                    "result": report.model_dump(mode="json"),
                    "source_sha256": source_digest(),
                },
                stream,
                indent=2,
                allow_nan=False,
            )
        print(
            f"Saved all {len(report.cases)} predeclared boundary cases; sampled counterexamples={report.sampled_counterexamples}; no continuous-time safety claim."
        )
        return
    if args.action == "refine-object":
        from oilfield_energy.modules.resources.contracts import ValidationObjectSettings
        from oilfield_energy.workflows.baseline_study.api import (
            verify_object_refinement,
        )

        from .adapters.source_snapshot import source_digest

        refinement_result = verify_object_refinement(
            StudyInput.model_validate_json(args.input.read_text(encoding="utf-8")),
            StudyResult.model_validate_json(args.result.read_text(encoding="utf-8")),
            ValidationObjectSettings.model_validate_json(args.object.read_text(encoding="utf-8")),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(
                {
                    "version": "object-refinement-artifact-v1",
                    "result": refinement_result.model_dump(mode="json"),
                    "source_sha256": source_digest(),
                },
                stream,
                indent=2,
                allow_nan=False,
            )
        print(
            f"Independent object numerical refinement: converged={refinement_result.converged}; no safety certificate."
        )
        return
    if args.action == "dlr-cycle":
        from oilfield_energy.modules.dispatch.api import run_dlr_cycle
        from oilfield_energy.modules.dispatch.contracts import DLRCycleRequest

        from .adapters.source_snapshot import source_digest

        request_dlr = DLRCycleRequest.model_validate_json(args.request.read_text(encoding="utf-8"))
        cycle = run_dlr_cycle(request_dlr)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(
                {
                    "version": "dlr-cycle-artifact-v1",
                    "request": request_dlr.model_dump(mode="json"),
                    "result": cycle.model_dump(mode="json"),
                    "source_sha256": source_digest(),
                },
                stream,
                indent=2,
                allow_nan=False,
            )
        print(
            f"DLR original integrator: discharge={cycle.complete_discharge}, returned={cycle.returned}; no AC certification."
        )
        return
    if args.action in ("metrics", "paired-metrics"):
        if args.action == "metrics":
            from oilfield_energy.workflows.baseline_study.contracts import (
                PaperAssessment,
            )

            summary = paper_run_metrics(
                StudyInput.model_validate_json(args.input.read_text(encoding="utf-8")),
                StudyResult.model_validate_json(args.result.read_text(encoding="utf-8")),
                inventory_value_cny_per_stored_mwh=args.inventory_value,
                assessment=PaperAssessment.model_validate_json(args.assessment.read_bytes())
                if args.assessment
                else None,
                comparison=StudyComparison.model_validate_json(args.comparison.read_bytes())
                if args.comparison
                else None,
            )
        else:
            from .adapters.paper_metric_files import read_metrics

            summary = paired_paper_metrics(
                read_metrics(args.left),
                read_metrics(args.right),
                seed=args.seed,
                draws=args.draws,
            )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(summary.model_dump_json(indent=2))
        print("Saved recorded-evidence summary; no new experiment or safety proof executed.")
        return
    if args.action == "matrix":
        if args.family == "main":
            rows = paper_main_cases(args.seed)
        elif args.family == "recovery-grid":
            rows = paper_recovery_matrix()
        elif args.family == "services":
            rows = paper_service_matrix(args.seed)
        elif args.family == "ablations":
            rows = paper_ablation_matrix(args.seed)
        elif args.family == "budget-discard":
            rows = paper_budget_matrix(args.seed)
        else:
            rows = paper_independent_objects()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            for row in rows:
                stream.write(row.model_dump_json() + "\n")
        print(f"Wrote {len(rows)} configuration records; no preparation or experiment executed.")
        return
    if args.action == "reference":
        from .adapters.baseline_inputs import recipe_case
        from .adapters.baseline_planner_contracts import PackagedStudyRecipe
        from .adapters.coordination_reference import solve_coordination_reference
        from .adapters.reference_configuration import reference_configuration

        recipe = PackagedStudyRecipe.model_validate_json(args.recipe.read_text(encoding="utf-8"))
        report = solve_coordination_reference(
            recipe_case(recipe),
            reference_configuration(recipe, max_iterations=args.admm_iterations),
            seconds=args.seconds,
            compare_admm=args.compare_admm,
            relative_gap_tolerance=args.relative_gap_tolerance,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(report.model_dump_json(indent=2))
        print(f"R1: {report.status}; no physical experiment executed.")
        return
    from .adapters.baseline_inputs import recipe_case
    from .adapters.experiment_inputs import prepare_paper_scenario

    request = PaperPreparation.model_validate_json(args.request.read_text(encoding="utf-8"))
    started = perf_counter()
    recipe, study = prepare_paper_scenario(request)
    from .adapters.paper_comparison import prepare_comparison

    comparison = prepare_comparison(recipe, study, request.scenario.case_id)
    case = recipe_case(recipe)
    # Save nominal input separately; domain in input.json owns the guaranteed
    # envelope, observations own actuals. None of this grants future telemetry.
    nominal = {
        "version": "paper-nominal-source-v1",
        "source_model": recipe.source_model,
        "published_minute": 0,
        "time_minutes": [float(t * 60) for t in case.time_hours],
        "regions": [
            {
                "region": m.name,
                **{
                    key: {b: v.tolist() for b, v in getattr(m, key).items()}
                    for key in (
                        "load_p_mw",
                        "load_q_mvar",
                        "wind_available_mw",
                        "pv_available_mw",
                    )
                },
            }
            for m in case.microgrids
        ],
        "price_cny_per_mwh": case.price_cny_per_mwh.tolist(),
        "random_family": request.random_family,
        "seed": request.seed,
        "disturbance_model": recipe.disturbance_model,
    }
    args.output.mkdir(parents=True, exist_ok=False)
    for name, value in (
        ("paper-request", request),
        ("input", study),
        ("planner", recipe),
        ("comparison", comparison),
    ):
        (args.output / f"{name}.json").write_text(value.model_dump_json(indent=2), encoding="utf-8")
    (args.output / "nominal-source.json").write_text(
        json.dumps(nominal, indent=2), encoding="utf-8"
    )
    (args.output / "preparation.json").write_text(
        json.dumps(
            {
                "elapsed_seconds": perf_counter() - started,
                "formal_run_executed": False,
                "execution_minutes": len(study.observations),
                "forecast_minutes": len(study.domain.regions[0].forecasts),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Prepared {study.run_id}; no control experiment executed.")
