# pyright: strict
"""Compatibility names for packaged scenario assembly; no separate implementation."""

from oilfield_energy.workflows.baseline_study.contracts import (
    PhaseOneScenario,
    Profile,
    ScenarioSpec,
    StudyInput,
)
from .baseline_planner_contracts import PackagedStudyRecipe
from .experiment_inputs import scenario_recipe, prepare_recovery_scenario
from .experiment_inputs import COMMITMENTS as COMMITMENTS


def phase_recipe(
    spec: PhaseOneScenario, profile: Profile, seed: int
) -> PackagedStudyRecipe:
    return scenario_recipe(
        ScenarioSpec.model_validate(spec.model_dump()), profile, seed
    )


def prepare_phase_scenario(
    spec: PhaseOneScenario, profile: Profile, seed: int
) -> tuple[PackagedStudyRecipe, StudyInput]:
    return prepare_recovery_scenario(
        ScenarioSpec.model_validate(spec.model_dump()), profile, seed
    )
