"""Compatibility exports for bounded fixed-active AC reactive dispatch."""

from .bootstrap.adapters.reactive_correction import (
    correct_reactive_dispatch as correct_reactive_dispatch,
)
from .workflows.cluster_execution.reactive_correction import (
    ReactiveCorrection as ReactiveCorrection,
)
from .workflows.cluster_execution.reactive_correction import (
    reactive_response as reactive_response,
)
