"""Static vector/raster scientific figures from recorded plotting values."""

from hashlib import sha256
from io import BytesIO
from math import ceil, nan
from pathlib import Path
from typing import Protocol, cast

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import ListedColormap
from matplotlib.figure import Figure

from ..contracts import HeatmapPanel, PlotBand, PublicationPlot, RenderedArtifact


class _Axes(Protocol):
    """Typed view of the SDK calls exercised by the rendering contract test."""

    def plot(
        self,
        x: tuple[float, ...],
        y: tuple[float, ...],
        *,
        label: str,
        color: str,
        linewidth: float,
        linestyle: str,
        marker: str,
    ) -> object: ...
    def set_title(self, text: str, *, fontsize: int) -> object: ...
    def set_xlabel(self, text: str, *, fontsize: int) -> object: ...
    def set_ylabel(self, text: str, *, fontsize: int) -> object: ...
    def grid(self, visible: bool, *, alpha: float) -> None: ...
    def legend(self, *, fontsize: int, loc: str) -> object: ...
    def tick_params(self, *, labelsize: int) -> None: ...
    def fill_between(
        self,
        x: tuple[float, ...],
        low: tuple[float, ...],
        high: tuple[float, ...],
        *,
        color: str,
        alpha: float,
    ) -> object: ...
    def imshow(
        self,
        values: list[list[int]],
        *,
        cmap: ListedColormap,
        vmin: int,
        vmax: int,
        origin: str,
        aspect: str,
    ) -> object: ...
    def set_xticks(self, ticks: list[int], labels: list[str]) -> object: ...
    def set_yticks(self, ticks: list[int], labels: list[str]) -> object: ...
    def text(
        self, x: int, y: int, value: str, *, ha: str, va: str, fontsize: int
    ) -> object: ...


class _Figure(Protocol):
    def add_subplot(self, rows: int, columns: int, index: int) -> _Axes: ...
    def suptitle(self, text: str, *, fontsize: int) -> object: ...
    def supxlabel(self, text: str, *, fontsize: int, wrap: bool) -> object: ...
    def savefig(self, stream: BytesIO, *, format: str, dpi: int) -> None: ...


class MatplotlibRenderer:
    def __init__(self, directory: Path):
        self.directory = directory

    def __call__(self, document: PublicationPlot) -> tuple[RenderedArtifact, ...]:
        rows = ceil(len(document.panels) / 2)
        native = Figure(figsize=(10, 3.1 * rows + 1), layout="constrained")
        FigureCanvasAgg(native)
        figure = cast(_Figure, native)
        figure.suptitle(document.title, fontsize=13)
        colors = ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9")
        for i, panel in enumerate(document.panels):
            axis = figure.add_subplot(rows, 2, i + 1)
            if isinstance(panel, HeatmapPanel):
                cells = {(c.x, c.y): c for c in panel.cells}
                pixels: list[list[int]] = []
                for j, y in enumerate(panel.y):
                    row: list[int] = []
                    for k, x in enumerate(panel.x):
                        cell = cells.get((x, y))
                        counts = (
                            (cell.passed, cell.failed, cell.unknown)
                            if cell
                            else (0, 0, 0)
                        )
                        total = sum(counts)
                        row.append(
                            4
                            if not total
                            else 3
                            if cell and cell.missing
                            else next(
                                (m for m, v in enumerate(counts) if v == total), 3
                            )
                        )
                        axis.text(
                            k,
                            j,
                            (
                                "/".join(map(str, counts))
                                + (
                                    f"\nmissing {cell.missing}"
                                    if cell and cell.missing
                                    else ""
                                )
                            )
                            if total
                            else "not run",
                            ha="center",
                            va="center",
                            fontsize=6,
                        )
                    pixels.append(row)
                axis.imshow(
                    pixels,
                    cmap=ListedColormap(
                        ["#8fd3ad", "#f3a68c", "#cccccc", "#a8cfe8", "#ffffff"]
                    ),
                    vmin=0,
                    vmax=4,
                    origin="lower",
                    aspect="auto",
                )
                axis.set_xticks(list(range(len(panel.x))), [f"{v:g}" for v in panel.x])
                axis.set_yticks(list(range(len(panel.y))), [f"{v:g}" for v in panel.y])
                axis.set_title(panel.title, fontsize=10)
                axis.set_xlabel(panel.x_label, fontsize=9)
                axis.set_ylabel(panel.y_label, fontsize=9)
                axis.tick_params(labelsize=8)
                continue
            for j, line in enumerate(panel.lines):
                if isinstance(line, PlotBand):
                    axis.fill_between(
                        line.x,
                        tuple(nan if v is None else v for v in line.low),
                        tuple(nan if v is None else v for v in line.high),
                        color=colors[j % len(colors)],
                        alpha=0.18,
                    )
                    for x, low, high in zip(line.x, line.low, line.high, strict=True):
                        if low is not None and high is not None:
                            axis.plot(
                                (x, x),
                                (low, high),
                                label="_nolegend_",
                                color=colors[j % len(colors)],
                                linewidth=1.0,
                                linestyle="-",
                                marker="_",
                            )
                axis.plot(
                    line.x,
                    tuple(nan if y is None else y for y in line.y),
                    label=line.label,
                    color=colors[j % len(colors)],
                    linewidth=1.4,
                    linestyle=("-", "--", ":", "-.")[j % 4],
                    marker="o" if len(line.x) == 1 else "",
                )
            axis.set_title(panel.title, fontsize=10)
            axis.set_xlabel(panel.x_label, fontsize=9)
            axis.set_ylabel(panel.y_label, fontsize=9)
            axis.grid(True, alpha=0.2)
            axis.legend(fontsize=7, loc="best")
            axis.tick_params(labelsize=8)
        figure.supxlabel(document.note, fontsize=7, wrap=True)
        self.directory.mkdir(parents=True, exist_ok=False)
        artifacts: list[RenderedArtifact] = []
        for extension in document.formats:
            stream = BytesIO()
            figure.savefig(stream, format=extension, dpi=200)
            value = stream.getvalue()
            name = f"figure.{extension}"
            with (self.directory / name).open("xb") as destination:
                destination.write(value)
            artifacts.append(
                RenderedArtifact(
                    format=extension, name=name, sha256=sha256(value).hexdigest()
                )
            )
        return tuple(artifacts)
