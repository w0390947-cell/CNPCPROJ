"""Bind comparison metadata to the actual prepared planner and input."""

import json
from hashlib import sha256

from oilfield_energy.workflows.baseline_study.contracts import (
    StudyComparison,
    StudyInput,
)

from .baseline_inputs import recipe_case
from .baseline_planner import candidate_configuration_parts, candidate_for_study
from .baseline_planner_contracts import PackagedStudyRecipe


def prepare_comparison(
    recipe: PackagedStudyRecipe, study: StudyInput, case_id: str
) -> StudyComparison:
    # Reconstruct and validate configuration, not an optimization or experiment.
    case = recipe_case(recipe)
    candidate_for_study(case, recipe.planner, study)
    if recipe.run_id != study.run_id or recipe.seed != study.seed:
        raise ValueError("comparison recipe and input run/seed differ")
    settings_json, context = candidate_configuration_parts(
        case, study.domain, recipe.planner
    )
    common = json.loads(settings_json)
    common.pop("profile", None)
    common.pop("coordination_ablation", None)
    return StudyComparison(
        case_id=case_id,
        input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
        profile=study.settings.profile,
        coordination_ablation=recipe.planner.coordination_ablation,
        candidate_configuration_sha256=study.candidate_configuration_sha256,
        planner_settings_json=settings_json,
        planner_context=context,
        common_planner_sha256=sha256(
            (
                json.dumps(
                    common, sort_keys=True, separators=(",", ":"), allow_nan=False
                )
                + context
            ).encode()
        ).hexdigest(),
    )
