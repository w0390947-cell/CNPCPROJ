# pyright: strict
"""Finite plotting read models with explicit units, missing values and provenance."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Value(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class PlotLine(Value):
    label: str
    x: tuple[float, ...]
    y: tuple[float | None, ...]

    @model_validator(mode="after")
    def axes(self) -> "PlotLine":
        if not self.x or len(self.x) != len(self.y) or tuple(sorted(self.x)) != self.x:
            raise ValueError(
                "plot coordinates must be nonempty, aligned and chronological"
            )
        return self


class PlotBand(PlotLine):
    low: tuple[float | None, ...]
    high: tuple[float | None, ...]

    @model_validator(mode="after")
    def bounds(self) -> "PlotBand":
        if (
            len(self.low) != len(self.x)
            or len(self.high) != len(self.x)
            or any(
                (a is None) != (b is None)
                or (a is not None and b is not None and a > b)
                for a, b in zip(self.low, self.high, strict=True)
            )
        ):
            raise ValueError("plot band axes/bounds differ")
        return self


class PlotPanel(Value):
    title: str
    x_label: str
    y_label: str
    lines: tuple[PlotLine | PlotBand, ...] = Field(min_length=1)


class HeatmapCell(Value):
    x: float
    y: float
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    unknown: int = Field(ge=0)
    missing: int = Field(default=0, ge=0)


class HeatmapPanel(Value):
    kind: Literal["outcome_heatmap"] = "outcome_heatmap"
    title: str
    x_label: str
    y_label: str
    x: tuple[float, ...]
    y: tuple[float, ...]
    cells: tuple[HeatmapCell, ...]

    @model_validator(mode="after")
    def axes(self) -> "HeatmapPanel":
        if (
            not self.x
            or not self.y
            or tuple(sorted(set(self.x))) != self.x
            or tuple(sorted(set(self.y))) != self.y
        ):
            raise ValueError("heatmap axes must be nonempty, sorted and unique")
        if len({(c.x, c.y) for c in self.cells}) != len(self.cells) or any(
            c.x not in self.x or c.y not in self.y for c in self.cells
        ):
            raise ValueError("heatmap cells must have distinct declared coordinates")
        return self


class PlotSource(Value):
    role: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PublicationPlot(Value):
    version: Literal["recorded-paper-plot-v1", "recorded-paper-plot-v2"] = (
        "recorded-paper-plot-v1"
    )
    title: str
    panels: tuple[PlotPanel | HeatmapPanel, ...] = Field(min_length=1, max_length=512)
    sources: tuple[PlotSource, ...] = Field(min_length=1)
    note: str
    formats: tuple[Literal["pdf", "svg", "png"], ...] = ("pdf", "svg", "png")

    @model_validator(mode="after")
    def distinct_formats(self) -> "PublicationPlot":
        if self.version == "recorded-paper-plot-v1" and any(
            isinstance(p, HeatmapPanel) for p in self.panels
        ):
            raise ValueError("heatmaps require plot v2")
        if not self.formats or len(set(self.formats)) != len(self.formats):
            raise ValueError("plot formats must be nonempty and unique")
        return self


class RenderedArtifact(Value):
    format: Literal["pdf", "svg", "png"]
    name: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class RenderedPlot(Value):
    specification_sha256: str
    artifacts: tuple[RenderedArtifact, ...]
