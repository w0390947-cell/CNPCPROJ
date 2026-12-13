# pyright: strict
"""One comparison rule for statistics and source-bound trace projections."""

import json
from hashlib import sha256

from .contracts import StudyInput, StudyResult
from .contracts_comparison import ComparisonIdentity, StudyComparison


def comparison_identity(
    study: StudyInput, result: StudyResult, comparison: StudyComparison
) -> ComparisonIdentity:
    """Verify individual provenance before comparing common conditions.

    Keep ALL input fields except run naming, preparation notes, the bound
    candidate digest and the explicitly varied checking profile. In particular,
    retain budgets, physical models, prefixes, terminal targets and valuations.
    States/actions produced by the controller are deliberately not compared.
    """
    comparison = StudyComparison.model_validate(comparison.model_dump())
    digest = sha256(study.model_dump_json().encode()).hexdigest()
    if (
        result.input_sha256 != digest
        or comparison.input_sha256 != digest
        or result.run_id != study.run_id
        or result.seed != study.seed
        or comparison.profile != study.settings.profile
        or comparison.candidate_configuration_sha256
        != study.candidate_configuration_sha256
    ):
        raise ValueError("comparison input/result/configuration identity mismatch")
    common = study.model_dump(
        mode="json",
        exclude={"run_id", "preparation_notes", "candidate_configuration_sha256"},
    )
    common["settings"] = study.settings.model_dump(mode="json", exclude={"profile"})
    common["common_planner_sha256"] = comparison.common_planner_sha256
    return ComparisonIdentity(
        case_id=comparison.case_id,
        variant=f"{result.method}/{comparison.profile}/{comparison.coordination_ablation}",
        common_input_sha256=sha256(
            json.dumps(
                common, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest(),
        comparison_sha256=sha256(comparison.model_dump_json().encode()).hexdigest(),
    )
