from __future__ import annotations

import sys
import unittest
from pathlib import Path

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.legacy_case_fixture import build_synthetic_case
from oilfield_energy.scenario_events import (
    EventTimeAxis,
    EventType,
    ScenarioEvent,
    apply_physical_events,
)
from oilfield_energy.modules.studies.contracts import ScenarioEventRecord
from oilfield_energy.service import SimulationRequest


class ScenarioEventTests(unittest.TestCase):
    def test_retired_events_are_readable_only_in_recorded_inputs(self) -> None:
        for kind in ("pv_surge", "wind_surge"):
            with self.subTest(kind=kind):
                payload = dict(event_id="noon", event_type=kind, target="SC",
                               time_axis="clock_minute", start=600, end=900, magnitude=1.5)
                record = ScenarioEventRecord.model_validate(payload)
                self.assertEqual(record.event_type, kind)
                with self.assertRaises(ValidationError):
                    ScenarioEvent.model_validate(payload)
                with self.assertRaises(ValidationError):
                    SimulationRequest(events=[payload])

    def test_load_drop_scales_active_and_reactive_power_together(self) -> None:
        source = build_synthetic_case(steps=8)
        event = ScenarioEvent(
            event_id="load-drop",
            event_type=EventType.LOAD_DROP,
            target="YA_B",
            time_axis=EventTimeAxis.CLOCK_MINUTE,
            start=0,
            end=360,
            magnitude=0.7,
            label="负荷骤降",
        )
        changed = apply_physical_events(source, [event])
        before = source.microgrids[1]
        after = changed.microgrids[1]
        self.assertAlmostEqual(
            after.load_p_mw["YA_B_MAIN"][0], before.load_p_mw["YA_B_MAIN"][0] * 0.7
        )
        self.assertAlmostEqual(
            after.load_q_mvar["YA_B_MAIN"][0], before.load_q_mvar["YA_B_MAIN"][0] * 0.7
        )

    def test_event_validation_rejects_wrong_time_axis_and_duplicate_ids(self) -> None:
        with self.assertRaises(ValueError):
            ScenarioEvent(
                event_id="bad",
                event_type=EventType.LOAD_SURGE,
                target="SC",
                time_axis=EventTimeAxis.COORDINATION_ITERATION,
                start=1,
                end=2,
                magnitude=1.2,
                label="错误事件",
            )
        event = ScenarioEvent(
            event_id="duplicate",
            event_type=EventType.LOAD_SURGE,
            target="SC",
            time_axis=EventTimeAxis.CLOCK_MINUTE,
            start=600,
            end=720,
            magnitude=1.2,
            label="重复事件",
        )
        with self.assertRaises(ValueError):
            SimulationRequest(events=[event, event])


if __name__ == "__main__":
    unittest.main()
