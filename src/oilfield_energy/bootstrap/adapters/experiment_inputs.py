"""Assemble declared recovery scenarios using the existing packaged solvers."""

# pyright: strict

from oilfield_energy.workflows.baseline_study.contracts import (
    DeadlineTask,
    ScenarioSpec,
    StudyInput,
    PaperPreparation,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    Profile,
    TemporalPrefixFamily,
)
from oilfield_energy.workflows.cluster_execution.contracts import ExecutionPolicy
from .baseline_inputs import prepare_packaged_study
from .baseline_planner_contracts import HierarchicalPlannerSettings, PackagedStudyRecipe
from typing import Literal

COMMITMENTS = (0.365043994, 0.245889962, 0.230274278)


def scenario_recipe(
    spec: ScenarioSpec,
    profile: Profile,
    seed: int,
    *,
    source_model: Literal["packaged-day-v1", "paper-daily-v1"] = "packaged-day-v1",
) -> PackagedStudyRecipe:
    policy = ExecutionPolicy.model_validate(
        {
            "horizon_minutes": 240,
            "update_minutes": spec.update_minutes,
            "dynamic_tracking": {},
            "cluster_safety": {},
            "storage_reserve": {},
            "reserve_delivery": {"activation_slew_fraction_per_minute": 0.5},
            "storage_reachability": {},
            "reactive_planning": {},
            "network_coordination": {},
            "cluster_power_factor": {"target": 0.95},
            "coordination_recovery": {"max_recoordinations": 1},
            "second_inputs": {"load_fraction": 0, "renewable_fraction": 0},
        }
    )
    return PackagedStudyRecipe(
        version="packaged-baseline-input-v2"
        if source_model == "paper-daily-v1"
        else "packaged-baseline-input-v1",
        run_id=spec.case_id + "-" + profile + f"-{seed}",
        seed=seed,
        source_model=source_model,
        source_duration_minutes=spec.source_minutes,
        execution_minutes=spec.execution_minutes,
        deadline_minute=spec.deadline_minute,
        low_energy=spec.low_energy,
        branch_ratings_mva={"SC": {"SC_WIND_LINK": spec.branch_limit_mva}}
        if spec.branch_limit_mva is not None
        else {},
        cluster_import_limit_mw=spec.cluster_limit_mw,
        permit_unproven_initialization=True,
        temporal_family=TemporalPrefixFamily(),
        planner=HierarchicalPlannerSettings(
            policy=policy,
            profile=profile,
            required_reserves_mw=COMMITMENTS,
            original_deadline_minute=spec.deadline_minute,
        ),
    )


def prepare_recovery_scenario(
    spec: ScenarioSpec, profile: Profile, seed: int
) -> tuple[PackagedStudyRecipe, StudyInput]:
    if spec.experiment == "E5":
        raise ValueError("E5 requires the service preparation adapter")
    recipe = scenario_recipe(spec, profile, seed)
    study = prepare_packaged_study(recipe)
    return recipe, apply_scenario_events(study, spec, constant_price=True)


def prepare_paper_scenario(
    request: PaperPreparation,
) -> tuple[PackagedStudyRecipe, StudyInput]:
    spec = request.scenario
    source_minutes = max(
        spec.source_minutes, ((spec.execution_minutes + 240 + 14) // 15) * 15
    )
    recipe = scenario_recipe(
        spec.model_copy(update={"source_minutes": source_minutes}),
        request.profile,
        request.seed,
        source_model=request.source_model,
    )
    values = recipe.model_dump()
    values.update(
        version="packaged-baseline-input-v2",
        source_model=request.source_model,
        source_duration_minutes=source_minutes,
        disturbance_model="nominal-ar1-v1",
        random_family=request.random_family,
        region_copies=request.region_copies,
        heterogeneity_seed=request.heterogeneity_seed,
        execution_mode=request.execution_mode,
        storage_prefix_strategy=request.storage_prefix_strategy,
        initial_energy_fraction=request.initial_energy_fraction,
        decision_budget_seconds=request.decision_budget_seconds,
    )
    values["planner"] = recipe.planner.model_copy(
        update={
            "coordination_ablation": request.coordination_ablation,
            "minute_reference_tracking": True,
            "required_reserves_mw": tuple(
                x * request.reserve_scale for x in COMMITMENTS * request.region_copies
            ),
        }
    ).model_dump()
    recipe = PackagedStudyRecipe.model_validate(values)
    if spec.experiment == "E5":
        from .service_standby import prepare_service_recipe

        return prepare_service_recipe(
            recipe,
            request.request_family,
            request.seed,
            opposite=request.opposite_requests,
            second_minute=request.second_request_minute,
        )
    study = prepare_packaged_study(recipe)
    return recipe, apply_scenario_events(
        study, spec, constant_price=request.source_model == "packaged-day-v1"
    )


def apply_scenario_events(
    study: StudyInput, spec: ScenarioSpec, *, constant_price: bool
) -> StudyInput:
    tasks = list(study.tasks)
    for r in study.domain.regions:
        for direction in ("up", "down"):
            if spec.added_task or spec.enhanced_task:
                tasks.append(
                    DeadlineTask(
                        task_id=f"{r.region}:{direction}:"
                        + ("enhanced" if spec.enhanced_task else "additional"),
                        region=r.region,
                        direction=direction,
                        released_minute=8 if spec.enhanced_task else 5,
                        deadline_minute=spec.deadline_minute
                        if spec.enhanced_task
                        else 25,
                        required_mw=r.required_reserve_mw
                        * (1.1 if spec.enhanced_task else 1),
                        replaces_task_id=f"{r.region}:{direction}:initial"
                        if spec.enhanced_task
                        else None,
                    )
                )
    study = study.model_copy(
        update={
            "tasks": tuple(tasks),
            "forecast_releases": spec.releases,
            "faults": spec.faults,
            "prices_cny_per_mwh": (280.0,) * len(study.observations)
            if constant_price
            else study.prices_cny_per_mwh,
            "forecast_prices_cny_per_mwh": (280.0,)
            * len(study.forecast_prices_cny_per_mwh)
            if constant_price
            else study.forecast_prices_cny_per_mwh,
        }
    )
    return StudyInput.model_validate(study.model_dump())
