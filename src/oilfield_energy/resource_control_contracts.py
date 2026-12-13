"""Compatibility exports for resource control contracts."""

from .modules.dispatch.contracts import (
    ResourceSchedule,
    ResourceType,
    validate_resource_schedules,
)

__all__ = [
    "ResourceSchedule",
    "ResourceType",
    "validate_resource_schedules",
]
