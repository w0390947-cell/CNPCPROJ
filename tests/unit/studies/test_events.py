"""Applicability and archive compatibility for study events."""

import pytest
from pydantic import ValidationError

from oilfield_energy.modules.studies.api import validate_scenario_events
from oilfield_energy.modules.studies.contracts import ScenarioEvent, ScenarioEventRecord


def load_event(target="SC"):
    return ScenarioEvent(event_id="load", event_type="load_drop",
                         time_axis="clock_minute", target=target, start=0, end=15)


@pytest.mark.parametrize(
    "scenario,events,available_regions",
    [
        ("single_microgrid", [load_event("YA_B")], None),
        ("cluster_coordination", [load_event(), load_event()], None),
        ("cluster_coordination", [load_event("YA_B")], ["SC"]),
    ],
)
def test_load_event_scope_and_identity(scenario, events, available_regions):
    with pytest.raises(ValueError):
        validate_scenario_events(scenario, "SC", events, available_regions)


@pytest.mark.parametrize("kind", ["communication_packet_loss", "communication_outage"])
def test_retired_event_is_only_readable_as_evidence(kind):
    data = dict(event_id="old", event_type=kind, time_axis="coordination_iteration",
                target="SC", start=3, end=8)
    assert ScenarioEventRecord.model_validate(data).event_type == kind
    with pytest.raises(ValidationError):
        ScenarioEvent.model_validate(data)
