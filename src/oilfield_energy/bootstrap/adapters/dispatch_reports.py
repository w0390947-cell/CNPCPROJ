"""Serialize and render legacy CLI dispatch reports from recorded outputs."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, cast

import numpy as np
from numpy.typing import ArrayLike

from oilfield_energy.modules.dispatch.contracts import OptimizationResult
from oilfield_energy.modules.reporting.adapters.dispatch_figures import (
    plot_microgrid as plot_microgrid,
)
from oilfield_energy.modules.reporting.adapters.dispatch_figures import render_cluster_dispatch
from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase

if TYPE_CHECKING:
    from oilfield_energy.workflows.simulation.contracts_result import TimeSeriesPoint


def _json_ready(value: object) -> object:
    if isinstance(value, np.ndarray):
        return cast(object, value.tolist())
    if isinstance(value, (np.floating, np.integer)):
        return cast(object, value.item())
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in cast(dict[object, object], value).items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in cast(Sequence[object], value)]
    return value


def write_summary(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_json_ready(payload), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def write_case_data(path: Path, case: ProjectCase) -> None:
    """将程序化算例固化为可审阅、可替换的 JSON 输入快照。"""
    payload = {
        "notice": "SIMULATED RESEARCH DATA; NOT ACTUAL CNPC OR CHANGQING OILFIELD DATA.",
        "dataset_id": case.dataset_id,
        "dataset_revision": case.dataset_revision,
        "dataset_sha256": case.dataset_sha256,
        "profile_kind": case.profile_kind,
        "time_hours": case.time_hours,
        "price_cny_per_mwh": case.price_cny_per_mwh,
        "assumptions": asdict(case.assumptions),
        "cluster_import_limit_mw": case.cluster_import_limit_mw,
        "microgrids": [asdict(mg) for mg in case.microgrids],
    }
    write_summary(path, payload)


def write_legacy_single_timeseries(
    path: Path, points: Sequence[TimeSeriesPoint], region: str
) -> None:
    """Preserve the public CSV columns for the synthetic single-grid CLI."""
    aliases = {
        "min_voltage_pu": "minimum_voltage_pu",
        "max_voltage_pu": "maximum_voltage_pu",
        "loss_mw": "active_loss_mw",
    }
    with path.open("w", newline="", encoding="utf-8-sig") as table:
        fields = (
            "time_hour",
            "price_cny_per_mwh",
            "microgrid",
            "p_grid_optimized_mw",
            "q_grid_optimized_mvar",
            "power_factor",
            "wind_available_mw",
            "wind_used_mw",
            "pv_available_mw",
            "pv_used_mw",
            "storage_charge_mw",
            "storage_discharge_mw",
            "storage_energy_mwh",
            "svg_q_mvar",
            *aliases,
        )
        writer = csv.writer(table)
        writer.writerow(fields)
        for point in points:
            writer.writerow(
                region if key == "microgrid" else getattr(point, aliases.get(key, key))
                for key in fields
            )


def write_timeseries_csv(
    path: Path,
    case: ProjectCase,
    optimized: OptimizationResult,
    microgrid_names: Sequence[str],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "time_hour",
        "price_cny_per_mwh",
        "microgrid",
        "p_grid_optimized_mw",
        "q_grid_optimized_mvar",
        "power_factor",
        "wind_available_mw",
        "wind_used_mw",
        "pv_available_mw",
        "pv_used_mw",
        "storage_charge_mw",
        "storage_discharge_mw",
        "storage_energy_mwh",
        "svg_q_mvar",
        "min_voltage_pu",
        "max_voltage_pu",
        "loss_mw",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for name in microgrid_names:
            opt = optimized.microgrids[name]
            voltage = np.asarray(cast(ArrayLike, opt["voltage_pu"]))

            def sample(field: str, slot: int) -> float:
                return float(cast(Sequence[float], opt[field])[slot])

            for t, hour in enumerate(case.time_hours):
                writer.writerow(
                    {
                        "time_hour": float(hour),
                        "price_cny_per_mwh": float(case.price_cny_per_mwh[t]),
                        "microgrid": name,
                        "p_grid_optimized_mw": sample("p_grid_mw", t),
                        "q_grid_optimized_mvar": sample("q_grid_mvar", t),
                        "power_factor": sample("power_factor", t),
                        "wind_available_mw": sample("wind_available_mw", t),
                        "wind_used_mw": sample("wind_used_mw", t),
                        "pv_available_mw": sample("pv_available_mw", t),
                        "pv_used_mw": sample("pv_used_mw", t),
                        "storage_charge_mw": sample("storage_charge_mw", t),
                        "storage_discharge_mw": sample("storage_discharge_mw", t),
                        "storage_energy_mwh": sample("storage_energy_mwh", t + 1),
                        "svg_q_mvar": sample("svg_q_mvar", t),
                        "min_voltage_pu": float(np.min(voltage[:, t])),
                        "max_voltage_pu": float(np.max(voltage[:, t])),
                        "loss_mw": sample("loss_mw", t),
                    }
                )


def plot_cluster(
    path: Path,
    case: ProjectCase,
    optimized: OptimizationResult,
    names: Sequence[str],
) -> None:
    render_cluster_dispatch(
        path,
        case.time_hours,
        cast(ArrayLike, optimized.cluster["total_import_mw"]),
        case.cluster_import_limit_mw,
        [(name, cast(ArrayLike, optimized.microgrids[name]["p_grid_mw"])) for name in names],
    )
