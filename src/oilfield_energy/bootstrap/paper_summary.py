"""Aggregate independent runs or render a predeclared deadline/reserve grid."""

import argparse
import json
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path

from oilfield_energy.workflows.baseline_study.api import run_summary
from oilfield_energy.workflows.paper_reporting.api import deadline_heatmap
from oilfield_energy.workflows.paper_reporting.contracts import HeatmapRequest

from .adapters.paper_metric_files import read_metrics
from .adapters.paper_plot_files import render_pages
from .adapters.source_snapshot import source_digest


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    summary = actions.add_parser("summarize")
    summary.add_argument("--seed", type=int, required=True)
    summary.add_argument("--draws", type=int, default=10000)
    heatmap = actions.add_parser("heatmap-figures")
    heatmap.add_argument("--grid", type=Path, required=True)
    for action in (summary, heatmap):
        action.add_argument("metrics", type=Path, nargs="+")
        action.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        raise FileExistsError(args.output)
    rows = tuple(row for p in args.metrics for row in read_metrics(p))
    if args.action == "summarize":
        report = run_summary(rows, seed=args.seed, draws=args.draws)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        return
    request = HeatmapRequest.model_validate_json(args.grid.read_bytes())
    document = deadline_heatmap(rows, request)
    args.output.mkdir(parents=True)
    (args.output / "grid.json").write_text(
        request.model_dump_json(indent=2), encoding="utf-8"
    )
    (args.output / "metrics.jsonl").write_text(
        "".join(r.model_dump_json() + "\n" for r in rows), encoding="utf-8"
    )
    (args.output / "figure-specification.json").write_text(
        document.model_dump_json(indent=2), encoding="utf-8"
    )
    rendered = render_pages(document, args.output)
    (args.output / "manifest.json").write_text(
        json.dumps(
            {
                "version": "paper-heatmap-bundle-v1",
                "source_sha256": source_digest(),
                "rendered_pages": [r.model_dump(mode="json") for r in rendered],
                "files_sha256": {
                    p.relative_to(args.output).as_posix(): sha256(
                        p.read_bytes()
                    ).hexdigest()
                    for p in args.output.rglob("*")
                    if p.is_file()
                },
                "scope": "derived metric grid; retain original input/result/assessment bundles for physical replay",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
