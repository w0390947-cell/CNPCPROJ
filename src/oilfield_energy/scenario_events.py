"""Compatibility exports for simulation event inputs."""

from .modules.studies.contracts import EventTimeAxis, EventType, ScenarioEvent
from .workflows.simulation.scenarios import apply_physical_events

__all__ = ["EventTimeAxis", "EventType", "ScenarioEvent", "apply_physical_events"]
