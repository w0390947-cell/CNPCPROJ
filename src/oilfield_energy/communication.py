"""Compatibility exports for deterministic study communication."""

from .modules.studies.api import SimulatedCommunicationChannel
from .modules.studies.contracts import CommunicationMetrics

__all__ = ["CommunicationMetrics", "SimulatedCommunicationChannel"]
