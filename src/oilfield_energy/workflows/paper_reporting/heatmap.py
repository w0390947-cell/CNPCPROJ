# pyright: strict
"""Frozen deadline/amplitude grids; absent runs are neither failures nor unknown proofs."""

from hashlib import sha256

from oilfield_energy.modules.reporting.contracts import (
    HeatmapCell,
    HeatmapPanel,
    PlotSource,
    PublicationPlot,
)
from oilfield_energy.workflows.baseline_study.contracts import PaperRunMetrics

from .contracts import HeatmapRequest


def deadline_heatmap(rows: tuple[PaperRunMetrics, ...], request: HeatmapRequest) -> PublicationPlot:
    indexed: dict[tuple[str, int, float, int], PaperRunMetrics] = {}
    products: set[tuple[float, ...]] = set()
    contexts: set[str] = set()
    paired_inputs: dict[tuple[int, float, int], str] = {}
    valuations = {r.inventory_value_cny_per_stored_mwh for r in rows}
    if (
        len({(r.assessment.version, r.assessment.observation_mode) for r in rows if r.assessment})
        > 1
    ):
        raise ValueError("heatmap assessment versions or observation modes differ")
    if len(valuations) > 1:
        raise ValueError("heatmap valuation differs")
    for row in rows:
        report = row.assessment
        label = row.comparison.variant if row.comparison else row.method
        if (
            report is None
            or report.network_sha256 != request.network_sha256
            or report.grid_deadline_minute is None
        ):
            raise ValueError(
                "heatmap requires v4 metrics on one declared network and initial deadline"
            )
        total = sum(report.reserve_mw)
        contexts.add(report.grid_context_sha256)
        if (
            label not in request.variants
            or row.seed not in request.seeds
            or report.grid_deadline_minute not in request.deadlines
            or total not in request.total_reserve_mw
        ):
            raise ValueError("metric lies outside the frozen heatmap grid")
        products.add(tuple(round(r / total, 12) for r in report.reserve_mw))
        key = label, report.grid_deadline_minute, total, row.seed
        pair = report.grid_deadline_minute, total, row.seed
        external = row.comparison.common_input_sha256 if row.comparison else row.input_sha256
        if pair in paired_inputs and paired_inputs[pair] != external:
            raise ValueError("heatmap variants have different external input for one cell/seed")
        paired_inputs[pair] = external
        if key in indexed:
            raise ValueError("duplicate heatmap cell/variant/seed")
        indexed[key] = row
    if len(products) > 1:
        raise ValueError("reserve allocation proportions differ; plot separately")
    if len(contexts) > 1:
        raise ValueError("non-grid physical/evaluation conditions differ; plot separately")
    panels: list[HeatmapPanel] = []
    for label in request.variants:
        cells: list[HeatmapCell] = []
        for deadline in sorted(request.deadlines):
            for amplitude in sorted(request.total_reserve_mw):
                values: list[str] = []
                for seed in request.seeds:
                    row = indexed.get((label, deadline, amplitude, seed))
                    if row is not None and row.assessment is not None:
                        values.append(row.assessment.task_physical_success)
                cells.append(
                    HeatmapCell(
                        x=deadline,
                        y=amplitude,
                        passed=values.count("passed"),
                        failed=values.count("failed"),
                        unknown=values.count("unknown"),
                        missing=len(request.seeds) - len(values),
                    )
                )
        panels.append(
            HeatmapPanel(
                title=f"{label}: deadline and physical outcome",
                x_label="Original deadline (min)",
                y_label="Sum of declared regional reserve (MW)",
                x=tuple(float(x) for x in sorted(request.deadlines)),
                y=tuple(sorted(request.total_reserve_mw)),
                cells=tuple(cells),
            )
        )
    return PublicationPlot(
        version="recorded-paper-plot-v2",
        title="Frozen deadline-reserve grid",
        panels=tuple(panels),
        sources=(
            PlotSource(
                role="grid-request",
                sha256=sha256(request.model_dump_json().encode()).hexdigest(),
            ),
            *(
                PlotSource(
                    role=f"metric-{i}",
                    sha256=sha256(r.model_dump_json().encode()).hexdigest(),
                )
                for i, r in enumerate(rows)
            ),
        ),
        note="Cells: passed/failed/unknown run counts, missing runs separate. Green=all passed, red=all failed, gray=all unknown, blue=mixed or incomplete, white=not run. Full observed deadline certificates and physical outcomes; no feasibility extrapolation between cells.",
    )
