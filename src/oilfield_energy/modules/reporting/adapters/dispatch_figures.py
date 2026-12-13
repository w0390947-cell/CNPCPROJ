"""Render original single-grid and cluster dispatch figures with explicit canvases."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from numpy.typing import ArrayLike


class _Line(Protocol):
    def get_label(self) -> str: ...


class _Axes(Protocol):
    """Operations used by these plots, including missing dashboard samples."""

    def plot(
        self,
        x: ArrayLike | Sequence[float | None],
        y: ArrayLike | Sequence[float | None],
        *,
        label: str,
        color: str = ...,
        linewidth: float = ...,
        linestyle: str = ...,
    ) -> object: ...
    def axhline(self, y: float, *, color: str, linestyle: str, label: str) -> object: ...
    def set_xlabel(self, label: str) -> object: ...
    def set_ylabel(self, label: str) -> object: ...
    def grid(self, *, alpha: float) -> None: ...
    def legend(
        self,
        handles: Sequence[_Line] = ...,
        labels: Sequence[str] = ...,
        *,
        loc: str = ...,
        ncol: int = ...,
    ) -> object: ...
    def twinx(self) -> _Axes: ...
    def get_lines(self) -> list[_Line]: ...


class _Figure(Protocol):
    def subplots(self, rows: int, columns: int, *, sharex: bool) -> Sequence[_Axes]: ...
    def suptitle(self, title: str) -> object: ...
    def tight_layout(self) -> None: ...
    def savefig(self, path: Path, *, dpi: int) -> None: ...


def _agg_figure(size: tuple[float, float]) -> _Figure:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=size)
    FigureCanvasAgg(figure)
    return cast(_Figure, figure)


def plot_microgrid(
    path: Path,
    points: Sequence[Mapping[str, float | None]],
    name: str,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    def values(field: str) -> list[float | None]:
        return [point[field] for point in points]

    t = values("time_hour")
    fig = _agg_figure((11, 9))
    axes = fig.subplots(3, 1, sharex=True)
    axes[0].plot(t, values("p_grid_optimized_mw"), label="PCC import (optimized)", linewidth=2)
    axes[0].plot(
        t, values("p_grid_security_floor_mw"), color="red", linestyle=":", label="import floor"
    )
    axes[0].set_ylabel("MW")
    axes[0].legend(ncol=2)
    axes[0].grid(alpha=0.25)

    axes[1].plot(t, values("wind_available_mw"), label="wind available", color="#68a357")
    axes[1].plot(t, values("wind_used_mw"), label="wind used", color="#246b35")
    axes[1].plot(t, values("pv_available_mw"), label="PV available", color="#f6b73c")
    axes[1].plot(t, values("pv_used_mw"), label="PV used", color="#ce7e00")
    axes[1].set_ylabel("MW")
    axes[1].legend(ncol=4)
    axes[1].grid(alpha=0.25)

    net_storage = [
        float(discharge or 0) - float(charge or 0)
        for discharge, charge in zip(
            values("storage_discharge_mw"), values("storage_charge_mw"), strict=True
        )
    ]
    axes[2].plot(t, net_storage, label="storage net discharge", color="#4864aa")
    ax_soc = axes[2].twinx()
    ax_soc.plot(t, values("storage_energy_mwh"), label="stored energy", color="#9a4ea3")
    axes[2].set_ylabel("MW")
    ax_soc.set_ylabel("MWh")
    axes[2].set_xlabel("Hour")
    axes[2].grid(alpha=0.25)
    lines = axes[2].get_lines() + ax_soc.get_lines()
    axes[2].legend(lines, [line.get_label() for line in lines], loc="upper left")
    fig.suptitle(f"{name} dispatch")
    fig.tight_layout()
    fig.savefig(path, dpi=160)


def render_cluster_dispatch(
    path: Path,
    time_hours: ArrayLike,
    grid_import_mw: ArrayLike,
    import_limit_mw: float,
    regional_import_mw: Sequence[tuple[str, ArrayLike]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fig = _agg_figure((11, 7))
    axes = fig.subplots(2, 1, sharex=True)
    axes[0].plot(time_hours, grid_import_mw, label="optimized cluster import", linewidth=2)
    axes[0].axhline(import_limit_mw, color="red", linestyle=":", label="cluster limit")
    axes[0].set_ylabel("MW")
    axes[0].legend()
    axes[0].grid(alpha=0.25)
    for name, grid_import in regional_import_mw:
        axes[1].plot(time_hours, grid_import, label=name)
    axes[1].set_xlabel("Hour")
    axes[1].set_ylabel("PCC import (MW)")
    axes[1].legend(ncol=len(regional_import_mw))
    axes[1].grid(alpha=0.25)
    fig.suptitle("Coordinated multi-microgrid dispatch")
    fig.tight_layout()
    fig.savefig(path, dpi=160)
