"""Supported resource model entry points; no I/O or device execution authority."""
from .application import validation_device_path as validation_device_path

from .application import certify_device_transition as certify_device_transition
from .application import (
    check_device_endpoint_transition as check_device_endpoint_transition,
)
from .application import device_response as device_response
from .application import active_settling_resolution as active_settling_resolution
from .application import enclose_device_path as enclose_device_path
from .application import midpoint_state as midpoint_state
from .application import enclose_linear_energy as enclose_linear_energy
from .application import execute_tube_command as execute_tube_command
from .application import propagate_device_command as propagate_device_command
from .application import linear_power_means as linear_power_means
from .application import linear_storage_energy as linear_storage_energy
from .application import linear_storage_extrema as linear_storage_extrema
from .application import point_box as point_box
from .application import response_image as response_image
from .application import tube_contains as tube_contains
from .application import tube_hull as tube_hull
from .application import validate_device_box as validate_device_box
from .application import validate_resource_box as validate_resource_box
from .application import sample_device_path as sample_device_path
from .application import refine_device_path as refine_device_path
from .application import execute_available_path as execute_available_path
from .application import refine_available_path as refine_available_path
