"""Prescribed-command numerical acceptance on the packaged three-area network.

These tests do not run or rank a control method. The legacy StudyResult method
field is only the trace container required by the refinement API; its candidate
source and limitations explicitly identify prescribed-command diagnostics.
"""

from hashlib import sha256

import pytest

from oilfield_energy.bootstrap.adapters.baseline_inputs import recipe_case
from oilfield_energy.bootstrap.adapters.baseline_planner import planner_domain
from oilfield_energy.bootstrap.adapters.experiment_inputs import scenario_recipe
from oilfield_energy.modules.resources.contracts import (
    TubeCommand,
    ValidationObjectSettings,
)
from oilfield_energy.workflows.baseline_study.api import (
    IndependentObject,
    paper_independent_objects,
    verify_object_refinement,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    Decision,
    Frame,
    ScenarioSpec,
    StudyInput,
    StudyResult,
    StudySettings,
)
from tests.support.cluster_safety import observed


@pytest.fixture(scope="module")
def prescribed_trace():
    recipe = scenario_recipe(
        ScenarioSpec(
            case_id="E7-prescribed-numerical-acceptance",
            experiment="E1",
            execution_minutes=2,
            source_minutes=255,
            deadline_minute=2,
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
        run_id="E7-prescribed-numerical-acceptance",
        seed=1,
        domain=domain,
        terminal=anchor,
        tasks=(),
        prefixes=((anchor,),),
        observations=tuple(observed(domain, minute) for minute in range(2)),
        prices_cny_per_mwh=(200, 200),
        settings=StudySettings(horizon_minutes=1),
        candidate_source="prescribed two-minute charge/discharge diagnostic; no controller run",
    )
    executor = IndependentObject(ValidationObjectSettings())
    states = tuple(r.initial for r in domain.regions)
    rows = []
    for minute, storage_power in enumerate((-0.2, 0.2)):
        commands = tuple(
            TubeCommand(
                p_mw=tuple(
                    storage_power if resource.kind == "storage" else value
                    for resource, value in zip(r.devices.resources, u.p_mw, strict=True)
                ),
                q_mvar=u.q_mvar,
            )
            for r, u in zip(domain.regions, anchor, strict=True)
        )
        decision = Decision(
            method="P-common",
            minute=minute,
            command=commands,
            source="economic",
            elapsed_seconds=0,
            library_id="prescribed-command-diagnostic-no-controller",
            options_built=0,
        )
        row = executor(
            study,
            Frame(
                minute=minute,
                states=states,
                tasks=(),
                observed=study.observations[minute],
            ),
            decision,
        )
        rows.append(row)
        states = row.after
    trace = StudyResult(
        run_id=study.run_id,
        method="P-common",
        seed=study.seed,
        input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
        domain_id=domain.context_id,
        candidate_source=study.candidate_source,
        initialization_seconds=0,
        steps=tuple(rows),
        tasks=(),
        task_audits=(),
        total_cost_cny=sum(
            (r.purchase_cny or 0) + r.curtailment_cny + r.throughput_cny for r in rows
        )
        if all(r.purchase_cny is not None for r in rows)
        else None,
        end_energy_mwh=tuple(s.energy_mwh for s in states),
        effective_configuration=("PRESCRIBED_COMMAND_NUMERICAL_DIAGNOSTIC",),
        limitations=(
            "No planner, controller, deadlines or safety certificate tested by this trace.",
        ),
    )
    return study, trace


@pytest.mark.parametrize(
    "settings",
    paper_independent_objects(),
    ids=lambda s: f"{s.model}-tau{s.time_constant_multiplier}-delay{s.command_delay_seconds}-eta{s.eta_charge}",
)
def test_all_predeclared_objects_have_finite_refinement_evidence(
    prescribed_trace, settings, tmp_path
):
    study, trace = prescribed_trace
    result = verify_object_refinement(study, trace, settings)
    (tmp_path / "input.json").write_text(study.model_dump_json(), encoding="utf-8")
    (tmp_path / "prescribed-trace.json").write_text(
        trace.model_dump_json(), encoding="utf-8"
    )
    (tmp_path / "refinement.json").write_text(
        result.model_dump_json(indent=2), encoding="utf-8"
    )
    assert not result.safety_certified
    assert all(c.missing_network_observations == 0 for c in result.comparisons)
    # The finest pair must resolve this smooth, small, sign-changing command.
    # Retain the coarse comparison and its converged flag, even if it is false.
    assert result.comparisons[-1].within_tolerances, result.comparisons[-1]
