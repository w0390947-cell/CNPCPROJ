"""Short original-network L1 development acceptance, not a paper experiment batch."""

import json
import pytest
from oilfield_energy.bootstrap.adapters.baseline_inputs import recipe_case
from oilfield_energy.bootstrap.adapters.baseline_planner import planner_domain
from oilfield_energy.bootstrap.adapters.experiment_inputs import scenario_recipe
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.baseline_study.contracts import (
    ScenarioSpec,
    StudyInput,
    StudySettings,
)
from oilfield_energy.workflows.literature_service.api import run_dlr_ac
from oilfield_energy.workflows.literature_service.contracts import DLRACRequest
from tests.support.cluster_safety import observed


@pytest.mark.parametrize("correction_iterations", (0, 3))
def test_original_three_area_network_keeps_pcc_and_return_evidence(
    tmp_path, correction_iterations
):
    minutes = 8
    recipe = scenario_recipe(
        ScenarioSpec(
            case_id="L1-aggregate-network-acceptance",
            experiment="E1",
            execution_minutes=minutes,
            source_minutes=255,
            deadline_minute=minutes,
            low_energy=False,
        ),
        "full",
        1,
        source_model="paper-daily-v1",
    )
    domain = planner_domain(recipe_case(recipe), recipe.planner)
    anchor = tuple(
        TubeCommand(p_mw=r.initial.p_mw, q_mvar=r.initial.q_mvar)
        for r in domain.regions
    )
    study = StudyInput(
        run_id="L1-aggregate-network-acceptance",
        seed=1,
        domain=domain,
        terminal=anchor,
        prefixes=((anchor,),),
        tasks=(),
        observations=tuple(observed(domain, k) for k in range(minutes)),
        prices_cny_per_mwh=(200,) * minutes,
        settings=StudySettings(horizon_minutes=1),
        candidate_source="L1 dedicated physical input; frozen initial non-storage injections",
    )
    request = DLRACRequest(
        discharge_requests_mw=(0.3, 0.3),
        reserved_mwh=0.03,
        recovery_minutes=6,
        svg_shifts_mvar=(0,),
        scales=(1, 1.05, 0.5, 0),
        transfers=(-1, 1),
        projection_budget_seconds=60,
        loss_correction_iterations=correction_iterations,
    )
    (tmp_path / "input.json").write_text(
        study.model_dump_json(indent=2), encoding="utf-8"
    )
    (tmp_path / "request.json").write_text(
        request.model_dump_json(indent=2), encoding="utf-8"
    )
    result = run_dlr_ac(study, request)
    (tmp_path / "result.json").write_text(
        result.model_dump_json(indent=2), encoding="utf-8"
    )
    (tmp_path / "summary.json").write_text(
        json.dumps(
            {
                "endpoint_tracking": result.complete_endpoint_tracking,
                "sampled_tracking": result.complete_sampled_tracking,
                "returned": result.returned_at_end,
                "physical_certified": result.physical_certified,
                "attempts": [len(s.attempts) for s in result.steps],
                "errors_mw": [s.endpoint_tracking_error_mw for s in result.steps],
                "first_return_minute": result.first_return_minute,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    assert len(result.steps) == minutes
    assert all(len(step.physical.samples) == 61 for step in result.steps)
    assert all(s.physical.sampled_ac_unknown_seconds == 0 for s in result.steps)
    assert result.physical_certified
    assert result.returned_at_end
    assert result.complete_endpoint_tracking == (correction_iterations > 0)
    # Resist inventing a tracking success: actual losses remain in the record.
    assert not result.complete_sampled_tracking
    assert all(s.endpoint_tracking_error_mw is not None for s in result.steps[:2])
