"""Derive device-specific Q envelopes for one simulation active-power snapshot."""

from collections.abc import Iterable, Mapping
from math import isfinite, sqrt

from ...modules.dispatch.contracts import ResourceSchedule, ResourceType
from ...modules.resources.contracts import ReactiveCapability
from .contracts_numerical import MicrogridData

_TOLERANCE = 1e-9


def calculate_reactive_capabilities(
    microgrid: MicrogridData,
    schedules: Iterable[ResourceSchedule],
    active_power_mw: Mapping[str, float],
) -> tuple[ReactiveCapability, ...]:
    """Calculate each resource envelope from its current active output.

    Wind uses the field ``|Q| <= kP`` contract when configured, otherwise its
    converter MVA circle. PV and storage require explicit reactive authority;
    SVG uses its configured signed limits.
    """

    schedules = tuple(schedules)
    active = dict(active_power_mw)
    schedule_ids = {item.resource_id for item in schedules}
    if set(active) != schedule_ids:
        raise ValueError("active-power snapshot must cover every resource exactly")

    capabilities: list[ReactiveCapability] = []
    for schedule in schedules:
        p = float(active[schedule.resource_id])
        if not isfinite(p) or p < -_TOLERANCE:
            raise ValueError("resource active power must be nonnegative and finite")
        p = max(0.0, p)
        if schedule.resource_type is ResourceType.WIND:
            limit = microgrid.wind_reactive_capability(schedule.bus_id).limit_at(p)
            lower, upper = -limit, limit
        elif schedule.resource_type is ResourceType.PV:
            if microgrid.pv_can_control_reactive(schedule.bus_id):
                apparent = float(microgrid.pv_capacity_mva[schedule.bus_id])
                limit = sqrt(max(0.0, apparent * apparent - p * p))
            else:
                limit = 0.0
            lower, upper = -limit, limit
        elif schedule.resource_type is ResourceType.STORAGE:
            if microgrid.storage_reactive_enabled:
                apparent = float(microgrid.storage.s_max_mva)
                limit = sqrt(max(0.0, apparent * apparent - p * p))
            else:
                limit = 0.0
            lower, upper = -limit, limit
        elif schedule.resource_type is ResourceType.SVG:
            capability = microgrid.svg_capability()
            lower = capability.effective_q_min_mvar
            upper = capability.effective_q_max_mvar
        else:  # pragma: no cover - ResourceType makes this defensive only.
            raise ValueError(f"unsupported resource type: {schedule.resource_type}")
        capabilities.append(ReactiveCapability(schedule.resource_id, lower, upper))
    return tuple(capabilities)
