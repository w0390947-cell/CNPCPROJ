"""Paginate scientific figures and retain each exact rendering specification."""

from pathlib import Path

from oilfield_energy.modules.reporting.adapters.matplotlib_plot import (
    MatplotlibRenderer,
)
from oilfield_energy.modules.reporting.api import render_publication_plot
from oilfield_energy.modules.reporting.contracts import PublicationPlot, RenderedPlot


def render_pages(document: PublicationPlot, output: Path) -> tuple[RenderedPlot, ...]:
    rendered: list[RenderedPlot] = []
    for i in range(0, len(document.panels), 12):
        page = document.model_copy(update={"panels": document.panels[i : i + 12]})
        folder = "figure" if i == 0 else f"figure-{i // 12 + 1:02d}"
        (output / f"{folder}-specification.json").write_text(
            page.model_dump_json(indent=2), encoding="utf-8"
        )
        rendered.append(
            render_publication_plot(page, MatplotlibRenderer(output / folder))
        )
    return tuple(rendered)
