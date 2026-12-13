"""Replay and archive paper trace figures with recoverable inputs and hashes."""

import argparse
import json
import platform
from collections.abc import Sequence
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

from oilfield_energy.modules.reporting.contracts import PlotSource
from oilfield_energy.modules.resources.contracts import ValidationObjectSettings
from oilfield_energy.workflows.baseline_study.api import (
    IndependentObject,
    comparison_identity,
    evaluate_service_delivery,
    replay_study,
    verify_assessment_identity,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    PaperAssessment,
    StudyInput,
    StudyResult,
)
from oilfield_energy.workflows.paper_reporting.api import (
    comparison_trace_plot,
    observation_panels,
    study_trace_plot,
)

from .adapters.paper_figure_inputs import (
    FigureComparisonSet,
    FigureTraceFiles,
    read_comparison_traces,
)
from .adapters.paper_plot_files import render_pages
from .adapters.source_snapshot import source_digest


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, nargs="?")
    parser.add_argument("results", type=Path, nargs="*")
    parser.add_argument("--comparison-set", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--assessments",
        type=Path,
        nargs="+",
        help="one full-observation assessment per trace, in the same order",
    )
    parser.add_argument("--independent-object", type=Path)
    parser.add_argument("--withdraw-on-domain-exit", action="store_true")
    args = parser.parse_args(argv)
    if args.output.exists():
        raise FileExistsError(args.output)
    traces = ()
    if args.comparison_set:
        if args.input or args.results:
            parser.error(
                "--comparison-set cannot be combined with positional input/results"
            )
        traces = read_comparison_traces(args.comparison_set)
        studies = tuple(t.study for t in traces)
        results = tuple(t.result for t in traces)
    else:
        if args.input is None or not args.results:
            parser.error("provide INPUT RESULT ... or --comparison-set MANIFEST")
        study = StudyInput.model_validate_json(args.input.read_bytes())
        results = tuple(
            StudyResult.model_validate_json(p.read_bytes()) for p in args.results
        )
        studies = (study,) * len(results)
    settings = (
        ValidationObjectSettings.model_validate_json(
            args.independent_object.read_text(encoding="utf-8")
        )
        if args.independent_object
        else None
    )
    started_source = source_digest()
    document = (
        comparison_trace_plot(traces)
        if traces
        else study_trace_plot(studies[0], results)
    )
    assessments = tuple(
        PaperAssessment.model_validate_json(p.read_bytes())
        for p in (args.assessments or ())
    )
    if assessments:
        if len(assessments) != len(results):
            raise ValueError("one matching assessment per trace required")
        panels = list(document.panels)
        sources = list(document.sources)
        for i, (study, result, assessment) in enumerate(
            zip(studies, results, assessments, strict=True)
        ):
            verify_assessment_identity(study, result, assessment)
            label = (
                comparison_identity(study, result, traces[i].comparison).variant
                if traces
                else result.method
            )
            panels.extend(observation_panels(assessment, label))
            sources.append(
                PlotSource(
                    role=f"{label}:observation-assessment",
                    sha256=sha256(assessment.model_dump_json().encode()).hexdigest(),
                )
            )
        document = document.model_copy(
            update={"panels": tuple(panels), "sources": tuple(sources)}
        )
    replayed = tuple(
        replay_study(
            study,
            r,
            object_executor=IndependentObject(settings) if settings else None,
            withdraw_on_domain_exit=args.withdraw_on_domain_exit,
        )
        for study, r in zip(studies, results, strict=True)
    )
    args.output.mkdir(parents=True, exist_ok=False)
    for i, assessment in enumerate(assessments):
        (args.output / f"observation-assessment-{i:03d}.json").write_text(
            assessment.model_dump_json(indent=2), encoding="utf-8"
        )
    if traces:
        archive_rows: list[FigureTraceFiles] = []
        for index, trace in enumerate(traces):
            folder = f"traces/{index:03d}"
            (args.output / folder).mkdir(parents=True)
            for name, model in (
                ("input", trace.study),
                ("result", trace.result),
                ("comparison", trace.comparison),
            ):
                (args.output / folder / f"{name}.json").write_text(
                    model.model_dump_json(indent=2), encoding="utf-8"
                )
            archive_rows.append(
                FigureTraceFiles(
                    input=f"{folder}/input.json",
                    result=f"{folder}/result.json",
                    comparison=f"{folder}/comparison.json",
                )
            )
            if trace.study.service_requests:
                (args.output / folder / "service-assessment.json").write_text(
                    evaluate_service_delivery(
                        trace.study, trace.result
                    ).model_dump_json(indent=2),
                    encoding="utf-8",
                )
        (args.output / "comparison-set.json").write_text(
            FigureComparisonSet(traces=tuple(archive_rows)).model_dump_json(indent=2),
            encoding="utf-8",
        )
    else:
        (args.output / "input.json").write_text(
            studies[0].model_dump_json(indent=2), encoding="utf-8"
        )
        for r in results:
            (args.output / f"{r.method}.json").write_text(
                r.model_dump_json(indent=2), encoding="utf-8"
            )
            if studies[0].service_requests:
                (args.output / f"{r.method}-service-assessment.json").write_text(
                    evaluate_service_delivery(studies[0], r).model_dump_json(indent=2),
                    encoding="utf-8",
                )
    (args.output / "figure-specification.json").write_text(
        document.model_dump_json(indent=2), encoding="utf-8"
    )
    rendered_pages = render_pages(document, args.output)
    rendered = rendered_pages[0]
    files = {
        str(p.relative_to(args.output)).replace("\\", "/"): sha256(
            p.read_bytes()
        ).hexdigest()
        for p in sorted(args.output.rglob("*"))
        if p.is_file()
    }
    final_source = source_digest()
    (args.output / "manifest.json").write_text(
        json.dumps(
            {
                "version": "paper-trace-figure-bundle-v3"
                if assessments or len(rendered_pages) > 1
                else "paper-trace-figure-bundle-v2"
                if traces
                else "paper-trace-figure-bundle-v1",
                "rendered": rendered.model_dump(mode="json"),
                "rendered_pages": [p.model_dump(mode="json") for p in rendered_pages],
                "files_sha256": files,
                "source_sha256": started_source,
                "source_unchanged": started_source == final_source,
                "replayed_steps": replayed,
                "python": platform.python_version(),
                "matplotlib": version("matplotlib"),
                "independent_object": settings.model_dump(mode="json")
                if settings
                else None,
                "withdraw_on_domain_exit": args.withdraw_on_domain_exit,
                "scope": "recorded trace figures; no new control experiment or publication acceptance",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        f"Saved PDF/SVG/PNG and recoverable source bundle for {len(results)} replayed method(s)."
    )
