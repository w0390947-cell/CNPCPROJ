"""Describe the fixed example using the production model preparation path."""
from functools import lru_cache

from oilfield_energy.workflows.single_execution.contracts import SingleExampleInputs

from .project_dataset import build_synthetic_case
from .single_unified import describe_single_forecast, prepare_unified_single


@lru_cache(maxsize=1)
def describe_single_example() -> SingleExampleInputs:
    from .single_planning import single_execution_policy
    case = build_synthetic_case(steps=8)
    policy = single_execution_policy(None)
    domain, initial, intraday, _, total = prepare_unified_single(
        case, "SC", storage_enabled=True, packaged_inputs=True, events=[], policy=policy,
    )
    return SingleExampleInputs(
        region="SC", total=total, update_steps=policy.update_minutes,
        reference_time_hours=tuple(float(v) for v in case.time_hours),
        dataset_sha256=case.dataset_sha256 or "", domain=domain, initial=initial,
        execution_version=policy.single_execution_version,
        input_forecast=describe_single_forecast(intraday, policy.update_minutes),
    )
