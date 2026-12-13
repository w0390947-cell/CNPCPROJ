# pyright: strict
"""Bind the rendered artifacts to their immutable figure specification."""

from hashlib import sha256

from .contracts import PublicationPlot, RenderedPlot
from .ports import PlotRenderer


def render_publication_plot(
    document: PublicationPlot, renderer: PlotRenderer
) -> RenderedPlot:
    artifacts = renderer(document)
    if tuple(a.format for a in artifacts) != document.formats or len(
        {a.name for a in artifacts}
    ) != len(artifacts):
        raise ValueError("renderer did not produce every requested distinct artifact")
    return RenderedPlot(
        specification_sha256=sha256(document.model_dump_json().encode()).hexdigest(),
        artifacts=artifacts,
    )
