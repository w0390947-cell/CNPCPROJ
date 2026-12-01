"""Compatibility names for the shared patent-two device model."""

from oilfield_energy.modules.resources.api import (
    certify_device_transition as certify_cluster_device_transition,
)
from oilfield_energy.modules.resources.api import (
    execute_tube_command as execute_cluster_device_command,
)

__all__ = ["certify_cluster_device_transition", "execute_cluster_device_command"]
