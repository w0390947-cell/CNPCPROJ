"""Economic objective defaults and causal load changes for fleet profiles."""

from ...modules.dispatch.contracts import SingleEconomicObjective
from ...modules.studies.contracts import EventType, ScenarioEvent
from ..research_case.contracts import SingleFleetProfile


def fleet_economic_objective(
    region: str,
    requested: SingleEconomicObjective | None,
) -> SingleEconomicObjective:
    if requested is not None:
        return requested
    if region.lower() in {"huaziping", "pingqiao", "yushu", "xinzhai", "xinghe", "shaji"}:
        return "purchased_energy"
    return "cost"


def profile_load_events(
    study: SingleFleetProfile, region: str, events: list[ScenarioEvent]
) -> SingleFleetProfile:
    applicable = tuple(event for event in events if event.target == region)
    if not applicable:
        return study
    start = study.start.hour * 60 + study.start.minute
    ticks = range(start, start + study.periods * study.step_minutes, study.step_minutes)
    windows = [(event, *event.clock_window(start)) for event in applicable]
    for event, begin, end in windows:
        if (
            event.event_type not in (EventType.LOAD_DROP, EventType.LOAD_SURGE)
            or begin < ticks.start
            or end > ticks.stop
            or not any(begin <= minute < end for minute in ticks)
        ):
            raise ValueError(f"事件 {event.event_id} 超出运行类型或时间范围")

    def adjust(series: tuple[tuple[float, ...], ...]) -> tuple[tuple[float, ...], ...]:
        scaled = list(series)
        for event, begin, end in windows:
            for index, minute in enumerate(ticks):
                if begin <= minute < end:
                    scaled[index] = tuple(value * event.magnitude for value in scaled[index])
        return tuple(scaled)

    return study.model_copy(
        update={
            "p_load_mw": adjust(study.p_load_mw),
            "q_load_mvar": adjust(study.q_load_mvar),
        }
    )
