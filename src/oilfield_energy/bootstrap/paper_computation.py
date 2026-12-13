"""Explicit preparation and reporting commands for E4/E8 computation evidence."""

import argparse
import json
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path

from oilfield_energy.workflows.baseline_study.api import LibraryController
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    Frame,
    PaperAssessment,
    StudyInput,
)
from oilfield_energy.workflows.paper_realtime.api import (
    computation_matrix,
    computation_metrics,
    paired_computation_metrics,
    reference_computation_matrix,
    replay_asynchronous,
)
from oilfield_energy.workflows.paper_realtime.contracts import (
    AsyncRunResult,
    ComputationCase,
    ComputationMetrics,
    ComputationResources,
    ReferenceComputationCase,
)

from .adapters.baseline_optimizer import select_library
from .paper_experiments import main as prepare_main


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    matrix = actions.add_parser("compute-matrix")
    matrix.add_argument("family", choices=("E4", "E8", "R1"))
    matrix.add_argument("--seed", type=int, default=10001)
    prepare = actions.add_parser("compute-prepare")
    prepare.add_argument("request", type=Path)
    metric = actions.add_parser("compute-metrics")
    metric.add_argument("input", type=Path)
    metric.add_argument("result", type=Path)
    metric.add_argument("resources", type=Path)
    metric.add_argument("--inventory-value", type=float, required=True)
    metric.add_argument("--assessment", type=Path)
    metric.add_argument(
        "--physical-output",
        type=Path,
        help="also export unified run metrics for paired-metrics/summarize",
    )
    pair = actions.add_parser("compute-paired")
    pair.add_argument("left", type=Path)
    pair.add_argument("right", type=Path)
    pair.add_argument("--seed", type=int, required=True)
    pair.add_argument("--draws", type=int, default=10000)
    figures = actions.add_parser("compute-figures")
    figures.add_argument("metrics", type=Path, nargs="+")
    for command in (matrix, prepare, metric, pair, figures):
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        raise FileExistsError(args.output)
    if args.action == "compute-matrix":
        rows = (
            reference_computation_matrix(args.seed)
            if args.family == "R1"
            else computation_matrix(args.family, args.seed)
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            "".join(r.model_dump_json() + "\n" for r in rows), encoding="utf-8"
        )
        print(f"Saved {len(rows)} executable case descriptions; no experiment run.")
        return
    if args.action == "compute-prepare":
        payload = args.request.read_bytes()
        case = (
            ReferenceComputationCase.model_validate_json(payload)
            if json.loads(payload).get("version")
            == "paper-reference-computation-case-v1"
            else ComputationCase.model_validate_json(payload)
        )
        # Preparation API remains the authority; its command consumes one request file.
        args.output.parent.mkdir(parents=True, exist_ok=True)
        import tempfile

        with tempfile.TemporaryDirectory(prefix="paper-compute-") as temporary:
            request = Path(temporary) / "preparation.json"
            request.write_text(case.preparation.model_dump_json(), encoding="utf-8")
            prepare_main(["paper-prepare", str(request), "--output", str(args.output)])
        (args.output / "compute-case.json").write_text(
            case.model_dump_json(indent=2), encoding="utf-8"
        )
        if isinstance(case, ReferenceComputationCase):
            (args.output / "reference-command.json").write_text(
                json.dumps(
                    {
                        "argv": [
                            "reference-compute",
                            "planner.json",
                            "--launch-mode",
                            case.launch_mode,
                            "--repetitions",
                            str(case.repetitions),
                            "--seconds",
                            str(case.seconds),
                        ],
                        "scope": "resolve planner.json relative to this directory; choose a new output directory",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return
        (args.output / "compute-settings.json").write_text(
            case.settings.model_dump_json(indent=2), encoding="utf-8"
        )
        (args.output / "batch-request.json").write_text(
            json.dumps(
                {
                    "version": "paper-batch-request-v2",
                    "cases": [
                        {
                            "label": case.label,
                            "input": "input.json",
                            "planner_recipe": "planner.json",
                            "method": case.method,
                            "mode": "computational",
                            "async_settings": "compute-settings.json",
                        }
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return
    if args.action == "compute-metrics":
        study = StudyInput.model_validate_json(args.input.read_bytes())
        result = AsyncRunResult.model_validate_json(args.result.read_bytes())
        resources = ComputationResources.model_validate_json(
            args.resources.read_bytes()
        )

        def unused(frame: Frame, seconds: float) -> CandidateProposal:
            raise RuntimeError("reporting must not solve a new economic candidate")

        replay_asynchronous(
            study,
            result,
            LibraryController(study, result.trajectory.method, select_library, unused),
        )
        report = computation_metrics(
            study,
            result,
            resources,
            inventory_value=args.inventory_value,
            assessment=PaperAssessment.model_validate_json(args.assessment.read_bytes())
            if args.assessment
            else None,
        )
        if args.physical_output:
            args.physical_output.parent.mkdir(parents=True, exist_ok=True)
            with args.physical_output.open("x", encoding="utf-8") as stream:
                stream.write(report.physical.model_dump_json() + "\n")
    elif args.action == "compute-paired":

        def read(path: Path) -> tuple[ComputationMetrics, ...]:
            return tuple(
                ComputationMetrics.model_validate_json(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )

        report = paired_computation_metrics(
            read(args.left), read(args.right), seed=args.seed, draws=args.draws
        )
    else:
        from oilfield_energy.modules.reporting.adapters.matplotlib_plot import (
            MatplotlibRenderer,
        )
        from oilfield_energy.modules.reporting.api import render_publication_plot
        from oilfield_energy.workflows.paper_reporting.api import computation_plot

        rows = tuple(
            ComputationMetrics.model_validate_json(line)
            for path in args.metrics
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
        plot = computation_plot(rows)
        args.output.mkdir(parents=True)
        (args.output / "metrics.jsonl").write_text(
            "".join(r.model_dump_json() + "\n" for r in rows), encoding="utf-8"
        )
        (args.output / "specification.json").write_text(
            plot.model_dump_json(indent=2), encoding="utf-8"
        )
        render_publication_plot(plot, MatplotlibRenderer(args.output / "figure"))
        files = {
            p.relative_to(args.output).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in args.output.rglob("*")
            if p.is_file()
        }
        (args.output / "manifest.json").write_text(
            json.dumps(
                {
                    "files_sha256": files,
                    "scope": "recorded computation metrics; retain original run bundles for replay",
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report.model_dump_json(indent=2), encoding="utf-8")
