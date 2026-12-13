# pyright: strict
from typing import Protocol

from .contracts import PublicationPlot, RenderedArtifact


class PlotRenderer(Protocol):
    def __call__(self, document: PublicationPlot) -> tuple[RenderedArtifact, ...]: ...
