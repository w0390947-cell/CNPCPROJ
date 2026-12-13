"""对参数化算例应用可复现的预设事件，不修改原始算例对象。"""

from __future__ import annotations

from dataclasses import replace
from typing import cast

import numpy as np
from numpy.typing import NDArray

from oilfield_energy.modules.studies.contracts import ScenarioEvent

from .contracts_numerical import MicrogridData, ProjectCase


def _scaled_profile(
    values: dict[str, NDArray[np.generic]],
    mask: NDArray[np.bool_],
    factor: float,
) -> dict[str, NDArray[np.generic]]:
    updated: dict[str, NDArray[np.generic]] = {}
    for name, original in values.items():
        profile = np.asarray(original, dtype=float).copy()
        profile[mask] *= factor
        updated[name] = profile
    return updated


def _apply_physical_event(
    case: ProjectCase,
    microgrid: MicrogridData,
    event: ScenarioEvent,
) -> MicrogridData:
    minute = np.asarray(case.time_hours, dtype=float) * 60.0
    begin, end = event.clock_window(float(minute[0]))
    mask = (minute >= begin) & (minute < end)
    if not np.any(mask):
        return microgrid
    return replace(
        microgrid,
        load_p_mw=_scaled_profile(microgrid.load_p_mw, mask, event.magnitude),
        load_q_mvar=_scaled_profile(microgrid.load_q_mvar, mask, event.magnitude),
    )


def apply_physical_events(case: ProjectCase, events: list[ScenarioEvent]) -> ProjectCase:
    """Return the case with its scheduled load events applied."""
    if not events:
        return case
    microgrids: list[MicrogridData] = []
    for microgrid in case.microgrids:
        updated = microgrid
        for event in events:
            if event.target == microgrid.name:
                updated = _apply_physical_event(case, updated, event)
        microgrids.append(updated)
    return replace(case, microgrids=microgrids)


def _smooth_factor(
    rng: np.random.Generator, length: int, standard_deviation: float
) -> NDArray[np.float64]:
    raw = rng.normal(0.0, standard_deviation, length + 4)
    kernel = np.asarray([0.10, 0.20, 0.40, 0.20, 0.10])
    smooth = np.convolve(raw, kernel, mode="valid")[:length]
    return np.clip(1.0 + smooth, 0.80, 1.20)


def _apply_factor(values: NDArray[np.generic], factor: NDArray[np.float64]) -> NDArray[np.float64]:
    # The prepared profiles are real numeric arrays. Keep NumPy's existing promotion behavior.
    return np.asarray(cast(NDArray[np.float64], values)) * factor


def build_intraday_updated_case(
    case: ProjectCase,
    *,
    seed: int = 20260831,
    load_standard_deviation: float = 0.025,
    renewable_standard_deviation: float = 0.055,
) -> ProjectCase:
    """用平滑预测误差构造15分钟级日内更新场景。"""
    rng = np.random.default_rng(seed)
    T = len(case.time_hours)
    updated: list[MicrogridData] = []
    for mg in case.microgrids:
        load_factor = _smooth_factor(rng, T, load_standard_deviation)
        wind_factor = _smooth_factor(rng, T, renewable_standard_deviation)
        pv_factor = _smooth_factor(rng, T, renewable_standard_deviation)
        load_p = {bus: _apply_factor(values, load_factor) for bus, values in mg.load_p_mw.items()}
        load_q = {bus: _apply_factor(values, load_factor) for bus, values in mg.load_q_mvar.items()}
        wind = {
            bus: np.maximum(0.0, _apply_factor(values, wind_factor))
            for bus, values in mg.wind_available_mw.items()
        }
        pv = {
            bus: np.maximum(0.0, _apply_factor(values, pv_factor))
            for bus, values in mg.pv_available_mw.items()
        }
        updated.append(
            replace(
                mg,
                load_p_mw=load_p,
                load_q_mvar=load_q,
                wind_available_mw=wind,
                pv_available_mw=pv,
            )
        )
    return replace(case, microgrids=updated)
