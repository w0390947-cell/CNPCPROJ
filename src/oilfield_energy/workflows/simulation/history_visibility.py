"""Visibility and example selection for retained simulation requests."""

from typing import cast


def is_retired_request(record: object) -> bool:
    if not isinstance(record, dict):
        return False
    envelope = cast(dict[str, object], record)
    request = envelope.get("request", envelope)
    if not isinstance(request, dict):
        return False
    fields = cast(dict[str, object], request)
    if fields.get("scenario_type") == "communication_fault":
        return True
    events = fields.get("events")
    return isinstance(events, list) and any(
        isinstance(event, dict)
        and cast(dict[str, object], event).get("event_type")
        in ("communication_outage", "communication_packet_loss")
        for event in cast(list[object], events)
    )


def requires_local_editor(record: dict[str, object]) -> bool:
    version = record.get("research_version")
    if version == 2:
        return True
    return version in (3, 4) and not portable_case(record)


def portable_case(record: dict[str, object]) -> bool:
    case = cast(dict[str, object], record.get("case", {}))
    return bool(case.get("portable", False))


def is_fixed_example_request(record: dict[str, object], *, patent2: bool) -> bool:
    if patent2:
        return record.get("patent2_case") in {"normal", "low_energy"} and (
            record.get("scenario_type") == "cluster_coordination"
        )
    return (
        record.get("scenario_type") == "single_microgrid"
        and record.get("region") == "SC"
        and record.get("steps") == 8
        and record.get("storage_enabled") is True
        and not record.get("events")
        and record.get("single_boundary") is None
        and record.get("single_research") is None
    )
