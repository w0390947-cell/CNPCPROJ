"""Pure event applicability and scope rules."""

from collections.abc import Sequence

from .contracts import ScenarioEvent


def validate_scenario_events(
    scenario: str,
    region: str,
    events: Sequence[ScenarioEvent],
    available_regions: Sequence[str] | None = None,
) -> None:
    """Reject unsupported study conditions before any optimization starts."""
    if len(events) > 20 or len({event.event_id for event in events}) != len(events):
        raise ValueError("at most 20 events with unique event_id values are supported")
    for event in events:
        if scenario == "single_microgrid" and event.target != region:
            raise ValueError(f"event {event.event_id}: target is outside the selected microgrid")
        if available_regions is not None and event.target not in available_regions:
            raise ValueError(f"event {event.event_id}: target is absent from the supplied case")
