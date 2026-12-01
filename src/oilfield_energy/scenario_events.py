"""对参数化算例应用可复现的预设事件，不修改原始算例对象。"""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from .data import MicrogridData, ProjectCase
from .modules.studies.contracts import EventTimeAxis, EventType, ScenarioEvent


def _scaled_profile(
    values: dict[str, np.ndarray],
    mask: np.ndarray,
    factor: float,
) -> dict[str, np.ndarray]:
    updated: dict[str, np.ndarray] = {}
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


__all__ = [
    "EventTimeAxis", "EventType", "ScenarioEvent", "apply_physical_events",
]
