"""Public topology evaluation and operating-mode resolution."""

from .application import assess_n_minus_one, assess_network_model
from .application_legacy import (
    build_legacy_network_model_v2,
    validate_legacy_network_alignment,
)

__all__ = [
    "assess_n_minus_one",
    "assess_network_model",
    "build_legacy_network_model_v2",
    "validate_legacy_network_alignment",
]
