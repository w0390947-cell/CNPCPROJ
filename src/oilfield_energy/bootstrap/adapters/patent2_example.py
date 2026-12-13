"""Use the existing study builder; never replace computed outcomes with document values."""
from hashlib import sha256

from oilfield_energy.modules.studies.contracts import (
    Patent2Evidence,
    Patent2Inputs,
    Patent2Region,
    Patent2Scenario,
)
from oilfield_energy.workflows.cluster_execution.api import replay_cluster_safety
from oilfield_energy.workflows.cluster_execution.contracts import ClusterExecution
from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase

from .cluster_case import ClusterStudySpec, build_cluster_study
from .simulation_case import capture_cluster_input_region
from .source_snapshot import source_digest as source_digest
from .study_json import encode_study_json


def build_example(scenario: Patent2Scenario) -> ProjectCase:
    return build_cluster_study(ClusterStudySpec(low_energy=scenario == "low_energy"))


def describe_example(scenario: Patent2Scenario, case: ProjectCase | None = None) -> Patent2Inputs:
    case = case if case is not None else build_example(scenario)
    snapshot = encode_study_json(case)
    regions = tuple(
        Patent2Region.model_validate(capture_cluster_input_region(grid).model_dump())
        for grid in case.microgrids
    )
    return Patent2Inputs(scenario=scenario, regions=regions,
        price_cny_per_mwh=tuple(map(float, case.price_cny_per_mwh)),
        cluster_limit_mw=case.cluster_import_limit_mw,
        input_sha256=sha256(snapshot).hexdigest(), input_snapshot_json=snapshot.decode("utf-8"))


def finish_example(inputs: Patent2Inputs, execution: ClusterExecution | None, *, code_sha256: str | None = None) -> Patent2Evidence:
    replayed = None
    error = ""
    try:
        if execution is None or execution.safety is None or execution.safety.initial_continuation is None:
            error = "缺少初始认证或执行证据，未进行回放验证"
        else:
            # Verify the serialized evidence, not just the in-memory object.
            safety = type(execution.safety).model_validate_json(execution.safety.model_dump_json())
            replayed = replay_cluster_safety(safety)
    except (ValueError, RuntimeError, ArithmeticError) as exc:
        error = str(exc)
    return Patent2Evidence(inputs=inputs, replayed_minutes=replayed,
        replay_error=error, code_sha256=code_sha256 or source_digest(),
        code_snapshot_phase='before_run' if code_sha256 else 'after_run')
