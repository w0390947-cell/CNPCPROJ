"""Build reproducible held-input experiments from the packaged research case."""

from dataclasses import replace
from copy import deepcopy
from random import Random
import numpy as np

from oilfield_energy.data import ProjectCase
from oilfield_energy.workflows.baseline_study.api import (
    held_disturbances,
    storage_prefix_grid,
    temporal_prefixes,
    nominal_disturbances,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    DeadlineTask,
    StudyInput,
    StudySettings,
)
from oilfield_energy.workflows.cluster_execution.api import (
    construct_cluster_initial_continuation,
)
from oilfield_energy.modules.resources.contracts import TubeCommand
from .baseline_planner_contracts import PackagedStudyRecipe
from .baseline_planner import HierarchicalCandidate, planner_domain
from .cluster_case import ClusterStudySpec, build_cluster_study


def recipe_case(recipe: PackagedStudyRecipe) -> ProjectCase:
    case = build_cluster_study(
        ClusterStudySpec(
            source_start_minute=recipe.source_start_minute,
            duration_minutes=recipe.source_duration_minutes,
            low_energy=recipe.low_energy,
            initial_wind_fraction=recipe.initial_wind_fraction,
            activation_slew_fraction_per_minute=recipe.activation_slew_fraction_per_minute,
            branch_ratings_mva=recipe.branch_ratings_mva,
            cluster_import_limit_mw=recipe.cluster_import_limit_mw,
            source_model=recipe.source_model,
            initial_energy_fraction=recipe.initial_energy_fraction,
        )
    )
    if recipe.initial_commands and len(recipe.initial_commands) != len(case.microgrids):
        raise ValueError("initial command region axes differ")
    grids = []
    initial_domain = (
        planner_domain(case, recipe.planner) if recipe.initial_commands else None
    )
    for i, mg in enumerate(case.microgrids):
        if recipe.hold_source_inputs:
            mg = replace(
                mg,
                **{
                    key: {
                        bus: np.full_like(values, values[0])
                        for bus, values in getattr(mg, key).items()
                    }
                    for key in (
                        "load_p_mw",
                        "load_q_mvar",
                        "wind_available_mw",
                        "pv_available_mw",
                    )
                },
            )
        if recipe.initial_commands:
            command = recipe.initial_commands[i]
            assert initial_domain is not None
            ids = tuple(
                x.resource_id for x in initial_domain.regions[i].devices.resources
            )
            mg = replace(
                mg,
                initial_resource_p_mw=dict(zip(ids, command.p_mw, strict=True)),
                initial_resource_q_mvar=dict(zip(ids, command.q_mvar, strict=True)),
            )
        grids.append(mg)
    if recipe.region_copies > 1:
        grids = [
            replace(
                deepcopy(mg),
                name=mg.name if copy == 0 else f"{mg.name}__copy{copy + 1}",
            )
            for copy in range(recipe.region_copies)
            for mg in grids
        ]
        if recipe.heterogeneity_seed is not None:
            for i in range(len(case.microgrids), len(grids)):
                mg = grids[i]
                rng = Random(
                    f"paper-region-efficiency-v1:{recipe.heterogeneity_seed}:{mg.name}"
                )
                grids[i] = replace(
                    mg,
                    storage=replace(
                        mg.storage,
                        eta_charge=rng.uniform(0.93, 0.97),
                        eta_discharge=rng.uniform(0.93, 0.97),
                    ),
                )
    return replace(
        case,
        microgrids=grids,
        cluster_import_limit_mw=case.cluster_import_limit_mw * recipe.region_copies,
    )


def prepare_packaged_study(recipe: PackagedStudyRecipe) -> StudyInput:
    case = recipe_case(recipe)
    policy = recipe.planner.policy
    domain = planner_domain(case, recipe.planner)
    notes: tuple[str, ...] = ()
    try:
        terminal, _, _ = construct_cluster_initial_continuation(
            domain, enforce_legacy_reserve_gate=False
        )
    except ValueError as exc:
        if not recipe.permit_unproven_initialization:
            raise
        notes = ("initial construction unknown; no state clipping: " + str(exc),)
        terminal = tuple(
            TubeCommand(
                p_mw=tuple(
                    0.0 if x.kind == "storage" else p
                    for x, p in zip(r.devices.resources, r.initial.p_mw, strict=True)
                ),
                q_mvar=r.initial.q_mvar,
            )
            for r in domain.regions
        )
    upper: list[tuple[tuple[float, ...], ...]] = []
    for minute in range(recipe.execution_minutes):
        k = min(
            int(minute / (case.assumptions.dt_hours * 60)), len(case.time_hours) - 1
        )
        regional: list[tuple[float, ...]] = []
        for r, mg in zip(domain.regions, case.microgrids, strict=True):
            values: list[float] = []
            for x in r.devices.resources:
                if x.kind in ("wind", "pv"):
                    series = (
                        mg.wind_available_mw if x.kind == "wind" else mg.pv_available_mw
                    )
                    nominal = float(series[x.bus][k])
                    error = (
                        domain.policy.wind_nameplate_error
                        if x.kind == "wind"
                        else domain.policy.pv_nameplate_error
                    )
                    # Zero nominal solar is a known nighttime availability cap,
                    # not an invitation to manufacture nighttime solar energy.
                    values.append(
                        0.0
                        if x.kind == "pv" and nominal == 0
                        else min(x.p.high, nominal + x.p.high * error)
                    )
                else:
                    values.append(0.0)
            regional.append(tuple(values))
        upper.append(tuple(regional))
    observations = held_disturbances(
        domain,
        recipe.execution_minutes,
        seed=recipe.seed,
        family=recipe.random_family,
        availability_upper=tuple(upper),
    )
    if recipe.disturbance_model == "nominal-ar1-v1":
        nominal = tuple(
            tuple(
                tuple(
                    float(
                        (
                            mg.wind_available_mw
                            if x.kind == "wind"
                            else mg.pv_available_mw
                        )[x.bus][int(minute / (case.assumptions.dt_hours * 60))]
                    )
                    if x.kind in ("wind", "pv")
                    else 0.0
                    for x in r.devices.resources
                )
                for r, mg in zip(domain.regions, case.microgrids, strict=True)
            )
            for minute in range(recipe.execution_minutes)
        )
        observations = nominal_disturbances(
            domain, nominal, seed=recipe.seed, family=recipe.random_family
        )
    return StudyInput(
        run_id=recipe.run_id,
        preparation_notes=notes,
        seed=recipe.seed,
        domain=domain,
        terminal=terminal,
        prefixes=(
            temporal_prefixes(
                domain,
                recipe.temporal_family,
                storage_strategy=recipe.storage_prefix_strategy,
            )
            if recipe.temporal_family is not None
            else (
                storage_prefix_grid(domain, None, recipe.library_grid)[0]
                if recipe.library_grid is not None
                else ((),)
            )
        ),
        observations=observations,
        tasks=tuple(
            DeadlineTask(
                task_id=f"{r.region}:{direction}:initial",
                region=r.region,
                direction=direction,
                released_minute=0,
                deadline_minute=recipe.deadline_minute,
                required_mw=r.required_reserve_mw,
            )
            for r in domain.regions
            for direction in ("up", "down")
        ),
        prices_cny_per_mwh=tuple(
            float(
                case.price_cny_per_mwh[
                    min(
                        int(minute / (case.assumptions.dt_hours * 60)),
                        len(case.time_hours) - 1,
                    )
                ]
            )
            for minute in range(recipe.execution_minutes)
        ),
        forecast_prices_cny_per_mwh=tuple(
            float(
                case.price_cny_per_mwh[
                    min(
                        int(minute / (case.assumptions.dt_hours * 60)),
                        len(case.time_hours) - 1,
                    )
                ]
            )
            for minute in range(recipe.source_duration_minutes)
        ),
        settings=StudySettings(
            mode=recipe.execution_mode,
            profile=recipe.planner.profile,
            horizon_minutes=policy.horizon_minutes,
            planning_interval_minutes=1
            if recipe.planner.minute_reference_tracking
            else policy.update_minutes,
            decision_budget_seconds=recipe.decision_budget_seconds,
            evaluation_budget_seconds=recipe.evaluation_budget_seconds,
            initialization_budget_seconds=recipe.initialization_budget_seconds,
            throughput_cny_per_mwh=case.assumptions.storage_degradation_cny_per_mwh,
            curtailment_cny_per_mwh=case.assumptions.curtailment_cost_cny_per_mwh,
        ),
        candidate_source="hierarchical-minute-reference-v1"
        if recipe.planner.minute_reference_tracking
        else "hierarchical-admm-strict-ac-v1",
        candidate_configuration_sha256=HierarchicalCandidate(
            case, domain, recipe.planner
        ).configuration_sha256,
    )
