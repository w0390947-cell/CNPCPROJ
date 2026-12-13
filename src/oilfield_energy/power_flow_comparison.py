"""Compatibility imports for fixed-state comparisons."""

from .bootstrap.adapters.fixed_state_comparison import (
    encode_comparison_value as _json_default,
)
from .bootstrap.adapters.fixed_state_comparison import (
    read_comparison_request,
    run_comparison_file,
    write_comparison_outputs,
)
from .bootstrap.adapters.fixed_state_comparison import (
    reject_unknown_record_fields as _reject_extra_keys,
)
from .workflows.study_execution.api import (
    build_operating_point,
    compare_fixed_states,
    device_capability_violations,
    perturb_snapshot,
)
from .workflows.study_execution.api import (
    device_capability_violations as _capability_violations,
)
from .workflows.study_execution.contracts import (
    BusLoadState,
    ComparisonRequest,
    DevicePerturbation,
    DeviceState,
    FixedStateSnapshot,
)

__all__ = [
    "BusLoadState",
    "ComparisonRequest",
    "DevicePerturbation",
    "DeviceState",
    "FixedStateSnapshot",
    "build_operating_point",
    "compare_fixed_states",
    "device_capability_violations",
    "perturb_snapshot",
    "read_comparison_request",
    "run_comparison_file",
    "write_comparison_outputs",
    "_capability_violations",
    "_json_default",
    "_reject_extra_keys",
]
