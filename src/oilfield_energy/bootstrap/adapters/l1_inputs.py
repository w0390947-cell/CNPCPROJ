"""Compose original three-region synthetic inputs for the explicitly declared L1 contract."""

from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.baseline_study.contracts import (
    ScenarioSpec,
    StudyInput,
    StudySettings,
)
from oilfield_energy.workflows.literature_service.api import prepare_l1_input
from oilfield_energy.workflows.literature_service.contracts import (
    L1NetworkCase,
    L1Request,
)

from .baseline_inputs import recipe_case
from .baseline_planner import planner_domain
from .experiment_inputs import scenario_recipe


def original_l1_input(
    request: L1Request, network: L1NetworkCase, seed: int
) -> StudyInput:
    if request.network_condition != network.condition:
        raise ValueError("L1 request and frozen network case differ")
    minutes = (
        len(request.search.discharge_requests_mw) + request.search.recovery_minutes
    )
    recipe = scenario_recipe(
        ScenarioSpec(
            case_id="L1-" + network.condition + "-" + request.direction,
            experiment="E1",
            execution_minutes=minutes,
            source_minutes=max(255, minutes + 240),
            deadline_minute=minutes,
            low_energy=False,
        ),
        "full",
        seed,
        source_model="paper-daily-v1",
    )
    domain = planner_domain(recipe_case(recipe), recipe.planner)
    baseline = tuple(
        TubeCommand(p_mw=r.initial.p_mw, q_mvar=r.initial.q_mvar)
        for r in domain.regions
    )
    # Nominal midpoint load realization is declared here; both controllers retain
    # the same original uncertainty envelopes and only see current observations.
    observations = tuple(
        tuple(
            r.forecasts[k].model_copy(
                update={
                    key: tuple(
                        PowerInterval(
                            low=(v.low + v.high) / 2, high=(v.low + v.high) / 2
                        )
                        for v in getattr(r.forecasts[k], key)
                    )
                    for key in ("load_p_mw", "load_q_mvar")
                }
            )
            for r in domain.regions
        )
        for k in range(minutes)
    )
    return prepare_l1_input(
        StudyInput(
            run_id=recipe.run_id,
            seed=seed,
            domain=domain,
            terminal=baseline,
            prefixes=((),),
            tasks=(),
            observations=observations,
            prices_cny_per_mwh=(200.0,) * minutes,
            forecast_prices_cny_per_mwh=(200.0,) * minutes,
            settings=StudySettings(
                horizon_minutes=1,
                decision_budget_seconds=request.search.projection_budget_seconds,
            ),
            candidate_source="L1 paper-daily-v1; nominal midpoint load; constant declared price 200 CNY/MWh",
        ),
        network,
    )
