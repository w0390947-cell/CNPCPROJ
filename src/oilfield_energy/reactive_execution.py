"""Compatibility exports for reactive capability and allocation."""

from .modules.control.api import allocate_bounded_reactive_power as allocate_bounded_reactive_power
from .modules.control.contracts import ReactiveAllocation as ReactiveAllocation
from .modules.resources.contracts import ReactiveCapability as ReactiveCapability
from .workflows.simulation.resource_reactive import (
    calculate_reactive_capabilities as calculate_reactive_capabilities,
)

__all__ = [
    "ReactiveAllocation",
    "ReactiveCapability",
    "allocate_bounded_reactive_power",
    "calculate_reactive_capabilities",
]
