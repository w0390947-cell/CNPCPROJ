"""Numerical checks for paper data, ablations and the same-model reference."""

from dataclasses import replace
from hashlib import sha256
from math import pi, sin

import numpy as np
import pytest

from oilfield_energy.bootstrap.adapters.baseline_planner import (
    HierarchicalCandidate,
    planner_domain,
)
from oilfield_energy.bootstrap.adapters.cluster_case import (
    ClusterStudySpec,
    build_cluster_study,
)
from oilfield_energy.bootstrap.adapters.coordination_reference import (
    solve_coordination_reference,
)
from oilfield_energy.bootstrap.adapters.experiment_inputs import scenario_recipe
from oilfield_energy.hierarchy_types import ADMMConfig
from oilfield_energy.workflows.baseline_study.api import (
    nominal_disturbances,
    paper_ablation_matrix,
    paper_independent_objects,
    paper_normal_reference,
    paper_recovery_matrix,
    paper_service_matrix,
    temporal_prefixes,
)
from tests.support.baseline_planner import planner_fixture


def test_daily_source_uses_nodal_base_and_covers_next_day_without_last_value_hold():
    original = build_cluster_study()
    case = build_cluster_study(
        ClusterStudySpec(source_model="paper-daily-v1", duration_minutes=1680)
    )
    assert len(case.time_hours) == 1680 and case.assumptions.dt_hours == 1 / 60
    for base, grid in zip(original.microgrids, case.microgrids, strict=True):
        for bus, values in grid.load_p_mw.items():
            assert values[720] == pytest.approx(
                base.load_p_mw[bus][0] * (0.9 + 0.1 * sin(2 * pi * 5 / 24))
            )
            assert values[1440] == pytest.approx(values[0])
            if base.load_p_mw[bus][0] != 0:
                assert values[1679] != values[1439]
        for bus, values in grid.pv_available_mw.items():
            assert values[0] == values[1440] == 0
            assert values[720] == pytest.approx(0.8 * grid.pv_capacity_mw[bus])
    assert case.price_cny_per_mwh[[0, 420, 1020, 1260, 1440]].tolist() == [
        200,
        280,
        400,
        280,
        200,
    ]
    assert all(
        m.storage.e_initial_mwh == b.storage.e_initial_mwh
        for m, b in zip(case.microgrids, original.microgrids, strict=True)
    )


def test_reference_numerical_overrides_are_recorded_without_changing_input():
    from oilfield_energy.bootstrap.adapters.reference_configuration import reference_configuration
    from oilfield_energy.workflows.baseline_study.contracts import ConvexReferenceResult

    recipe = scenario_recipe(paper_normal_reference().scenario, "full", 1)
    original = recipe.model_dump_json()
    defaults = reference_configuration(recipe)
    extended = reference_configuration(recipe, max_iterations=600)
    assert extended == replace(defaults, max_iterations=600)
    assert recipe.model_dump_json() == original
    case = build_cluster_study(ClusterStudySpec(duration_minutes=15))
    result = solve_coordination_reference(
        case, extended, compare_admm=True, relative_gap_tolerance=1e-7, seconds=30
    )
    assert result.status == "optimal"
    assert result.maximum_constraint_residual < 1e-6
    assert result.admm_iteration_limit == 600
    assert result.solver_relative_gap_tolerance == 1e-7
    old = result.model_dump(exclude={"admm_iteration_limit", "solver_relative_gap_tolerance"})
    restored = ConvexReferenceResult.model_validate(old)
    assert restored.admm_iteration_limit is None and restored.solver_relative_gap_tolerance is None
    with pytest.raises(ValueError):
        reference_configuration(recipe, max_iterations=0)
    for invalid in (0, 1, float("nan")):
        with pytest.raises(ValueError):
            solve_coordination_reference(case, defaults, relative_gap_tolerance=invalid)


def test_nominal_ar1_starts_at_forecast_not_clipped_interval_midpoint_and_separates_families():
    request = paper_normal_reference()
    recipe = scenario_recipe(request.scenario, "full", 10001)
    case = build_cluster_study(ClusterStudySpec(source_model="paper-daily-v1", duration_minutes=60))
    domain = planner_domain(case, recipe.planner)
    nominal = tuple(
        tuple(
            tuple(
                float((m.wind_available_mw if x.kind == "wind" else m.pv_available_mw)[x.bus][k])
                if x.kind in ("wind", "pv")
                else 0
                for x in r.devices.resources
            )
            for m, r in zip(case.microgrids, domain.regions, strict=True)
        )
        for k in range(60)
    )
    a = nominal_disturbances(domain, nominal, seed=10001, family=1)
    assert a == nominal_disturbances(domain, nominal, seed=10001, family=1)
    b = nominal_disturbances(domain, nominal, seed=10001, family=2)
    assert a[0] == b[0] and a[1:] != b[1:]
    for index, region in enumerate(domain.regions):
        assert a[0][index].available_mw == nominal[0][index]
        for k, row in enumerate(a):
            assert all(
                v >= floor
                for v, floor in zip(
                    row[index].available_mw,
                    region.forecasts[k].available_mw,
                    strict=True,
                )
            )
            for j, resource in enumerate(region.devices.resources):
                if resource.kind == "pv":
                    assert row[index].available_mw[j] == 0


def test_recovery_matrix_is_complete_and_does_not_select_by_outcome():
    rows = paper_recovery_matrix()
    assert len(rows) == 1500
    assert len({r.model_dump_json() for r in rows}) == 1500
    assert {r.scenario.deadline_minute for r in rows} == {5, 10, 15, 20, 30}
    assert {r.reserve_scale for r in rows} == {0.5, 0.75, 1, 1.25, 1.5}
    assert {r.seed for r in rows} == set(range(10001, 10031))
    assert sum(r.scenario.branch_limit_mva is not None for r in rows) == 750


def test_normalized_initial_energy_uses_each_devices_range():
    case = build_cluster_study(ClusterStudySpec(initial_energy_fraction=0.15))
    for m in case.microgrids:
        assert m.storage.e_initial_mwh == pytest.approx(
            m.storage.e_min_mwh + 0.15 * (m.storage.e_max_mwh - m.storage.e_min_mwh)
        )


@pytest.mark.parametrize("network", ["aggregate-v1", "branch-flow-socp-v1"])
def test_r1_central_solution_satisfies_shared_constraints_and_reports_infeasibility(
    network,
):
    case = build_cluster_study(ClusterStudySpec(duration_minutes=15))
    config = ADMMConfig(network_model=network)
    result = solve_coordination_reference(case, config, seconds=15)
    assert result.status == "optimal" and result.maximum_constraint_residual < 1e-6
    assert result.objective_cny is not None and not result.physical_execution_certified
    impossible = solve_coordination_reference(
        replace(case, cluster_import_limit_mw=8), config, seconds=15
    )
    assert "infeasible" in impossible.status
    assert impossible.objective_cny is None and impossible.p_grid_mw == ()


@pytest.mark.parametrize("network", ["aggregate-v1", "branch-flow-socp-v1"])
def test_fixed_input_reference_parameter_folding_preserves_optimum(network):
    from oilfield_energy.bootstrap.adapters.coordination_reference import (
        ReferenceWorkspace,
    )

    case = build_cluster_study(ClusterStudySpec(duration_minutes=15))
    workspace = ReferenceWorkspace()
    result = solve_coordination_reference(
        case, ADMMConfig(network_model=network), seconds=30, workspace=workspace
    )
    assert result.status == "optimal"
    # Solve the SAME small symbolic problem using the original DPP path. Compare
    # feasibility and objective, not one arbitrary optimum's individual controls.
    assert workspace.problem is not None
    original = workspace.problem.solve(
        solver="CLARABEL", ignore_dpp=False, tol_gap_abs=1e-7, tol_feas=1e-8
    )
    assert original == pytest.approx(result.objective_cny, abs=1e-5, rel=1e-7)
    assert max(float(np.max(c.violation())) for c in workspace.problem.constraints) < 1e-6


def test_planner_ablation_changes_identity_but_not_physical_domain():
    case, domain, settings = planner_fixture()
    baseline = HierarchicalCandidate(case, domain, settings)
    for profile in ("A3", "A4"):
        modified = HierarchicalCandidate(
            case, domain, settings.model_copy(update={"coordination_ablation": profile})
        )
        assert modified.domain == baseline.domain
        assert modified.configuration_sha256 != baseline.configuration_sha256
    # Default addition must not invalidate archived candidate configuration hashes.
    import json
    from dataclasses import asdict

    expected = sha256(
        (
            settings.model_dump_json(exclude={"coordination_ablation", "minute_reference_tracking"})
            + domain.context_id
            + json.dumps(asdict(case.assumptions), sort_keys=True)
            + repr(tuple(map(float, case.price_cny_per_mwh)))
        ).encode()
    ).hexdigest()
    assert baseline.configuration_sha256 == expected


def test_additional_matrices_cover_prespecified_factors_without_running_them():
    services = paper_service_matrix()
    assert len(services) == len({r.model_dump_json() for r in services}) == 40
    assert {r.second_request_minute for r in services} == {None, 20, 60, 100}
    assert all(
        r.scenario.experiment == "E5"
        and r.scenario.execution_minutes >= (r.second_request_minute or 0) + 106
        for r in services
    )
    ablations = paper_ablation_matrix()
    assert len(ablations) == 28
    assert {r.coordination_ablation for r in ablations} == {"full", "A3", "A4"}
    objects = paper_independent_objects()
    assert len(objects) == len(set(objects)) == 33
    assert {r.command_delay_seconds for r in objects} == {0, 1, 5, 10}
    assert {r.time_constant_multiplier for r in objects} == {0.8, 1, 1.2, 1.5}


@pytest.mark.parametrize("copies", [1, 2, 4, 8])
def test_region_copy_and_sparse_family_preserve_axes_and_cap(copies):
    from oilfield_energy.bootstrap.adapters.baseline_inputs import recipe_case
    from oilfield_energy.bootstrap.adapters.baseline_planner_contracts import (
        PackagedStudyRecipe,
    )

    request = paper_normal_reference()
    base = scenario_recipe(request.scenario, "full", 10001)
    values = base.model_dump()
    values.update(
        version="packaged-baseline-input-v2",
        region_copies=copies,
        storage_prefix_strategy="axis-star",
    )
    values["planner"]["required_reserves_mw"] *= copies
    recipe = PackagedStudyRecipe.model_validate(values)
    case = recipe_case(recipe)
    assert len(case.microgrids) == len({m.name for m in case.microgrids}) == 3 * copies
    assert case.cluster_import_limit_mw == recipe_case(base).cluster_import_limit_mw * copies
    domain = planner_domain(case, recipe.planner)
    prefixes = temporal_prefixes(domain, recipe.temporal_family, storage_strategy="axis-star")
    assert len(prefixes) <= recipe.temporal_family.max_prefixes
    assert all(len(command) == 3 * copies for prefix in prefixes for command in prefix)
    if copies > 1:
        first, copied = case.microgrids[0], case.microgrids[3]
        bus = first.buses[0]
        assert first.load_p_mw[bus] is not copied.load_p_mw[bus]


@pytest.mark.parametrize("ablation", ["A3", "A4"])
def test_ablation_settings_reach_real_numerical_calls(monkeypatch, ablation):
    from oilfield_energy.bootstrap.adapters import baseline_planner
    from oilfield_energy.workflows.baseline_study.contracts import Frame
    from tests.support.cluster_safety import observed

    case, domain, settings = planner_fixture()
    settings = settings.model_copy(update={"coordination_ablation": ablation})
    coordinate = baseline_planner.run_admm_coordination
    recover = baseline_planner.solve_with_reference_recovery
    models, joint = [], []

    def record_coordination(*args, **kwargs):
        models.append(kwargs["admm_config"].network_model)
        return coordinate(*args, **kwargs)

    def record_recovery(**kwargs):
        joint.append(kwargs["allow_joint_recovery"])
        return recover(**kwargs)

    monkeypatch.setattr(baseline_planner, "run_admm_coordination", record_coordination)
    monkeypatch.setattr(baseline_planner, "solve_with_reference_recovery", record_recovery)
    proposal = HierarchicalCandidate(case, domain, settings)(
        Frame(
            minute=0,
            states=tuple(r.initial for r in domain.regions),
            tasks=(),
            observed=observed(domain),
        ),
        90,
    )
    assert proposal.commands is not None, proposal.reason
    assert models and set(models) == {"aggregate-v1" if ablation == "A3" else "branch-flow-socp-v1"}
    assert joint == [ablation != "A4"]


def test_budget_matrix_uses_nested_fixed_seed_efficiency_heterogeneity():
    from oilfield_energy.bootstrap.adapters.baseline_inputs import recipe_case
    from oilfield_energy.bootstrap.adapters.baseline_planner_contracts import (
        PackagedStudyRecipe,
    )
    from oilfield_energy.workflows.baseline_study.api import paper_budget_matrix

    rows = paper_budget_matrix()
    assert len(rows) == 48
    assert {r.decision_budget_seconds for r in rows} == {1, 5, 15, 30, 45, 3600}
    base = scenario_recipe(paper_normal_reference().scenario, "full", 10001)

    def expanded(copies):
        values = base.model_dump() | {
            "version": "packaged-baseline-input-v2",
            "region_copies": copies,
            "heterogeneity_seed": 70001,
        }
        return recipe_case(PackagedStudyRecipe.model_validate(values))

    six, twelve = expanded(2), expanded(4)
    assert [m.storage for m in six.microgrids] == [m.storage for m in twelve.microgrids[:6]]
    assert six.microgrids[0].storage.eta_charge != six.microgrids[3].storage.eta_charge
    for first, new in zip(six.microgrids[:3], six.microgrids[3:], strict=True):
        assert first.storage.p_max_mw == new.storage.p_max_mw
        assert first.maximum_load_mw == new.maximum_load_mw
        assert first.storage.e_initial_mwh == new.storage.e_initial_mwh
