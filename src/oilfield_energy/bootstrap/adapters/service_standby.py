"""Shared E5 standby assembly, independent of catalog/recipe selection."""

from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.workflows.baseline_study.api import service_offers, single_storage_states
from oilfield_energy.workflows.baseline_study.contracts import ServiceFamily, StudyInput
from oilfield_energy.workflows.cluster_execution.api import certify_full_reserve_box

from .baseline_inputs import prepare_packaged_study
from .baseline_planner_contracts import PackagedStudyRecipe


def prepare_service_recipe(
    recipe: PackagedStudyRecipe,
    family: ServiceFamily,
    seed: int,
    *,
    opposite: bool = False,
    second_minute: int | None = None,
) -> tuple[PackagedStudyRecipe, StudyInput]:
    recipe = recipe.model_copy(update={"hold_source_inputs": True})
    prepared = prepare_packaged_study(recipe)
    recipe = recipe.model_copy(update={"initial_commands": prepared.terminal})
    study = prepare_packaged_study(recipe)
    certify_full_reserve_box(
        study.domain,
        tuple(point_box(state) for state in single_storage_states(study.domain)),
        0,
        study.terminal,
    )
    study = study.model_copy(
        update={
            "tasks": (),
            "service_requests": service_offers(
                study.domain,
                family,
                seed,
                opposite,
                second_minute,
                random_family=recipe.random_family,
            ),
        }
    )
    return recipe, StudyInput.model_validate(study.model_dump())
