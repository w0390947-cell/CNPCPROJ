"""Prepare E5 from a common proved standby state, independently of any method."""

from oilfield_energy.workflows.baseline_study.api import (
    service_scenario,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    Profile,
    ServiceFamily,
    StudyInput,
)

from .baseline_planner_contracts import PackagedStudyRecipe
from .experiment_inputs import scenario_recipe
from .service_standby import prepare_service_recipe


def prepare_service_scenario(
    family: ServiceFamily,
    seed: int,
    *,
    opposite: bool = False,
    second_minute: int | None = None,
    profile: Profile = "full",
) -> tuple[PackagedStudyRecipe, StudyInput]:
    # All families use exactly the same standby construction, not P's trajectory.
    spec = service_scenario(family, second_minute)
    recipe = scenario_recipe(spec, profile, seed).model_copy(
        update={"hold_source_inputs": True}
    )
    return prepare_service_recipe(
        recipe, family, seed, opposite=opposite, second_minute=second_minute
    )
