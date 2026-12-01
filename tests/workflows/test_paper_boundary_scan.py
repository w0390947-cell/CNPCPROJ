"""Predeclared network limits retain counterexamples, unknowns and null results."""

import pytest
from oilfield_energy.workflows.baseline_study.api import scan_network_boundary
from oilfield_energy.workflows.baseline_study.contracts import (
    Frame,
    NetworkBoundaryScan,
)
from tests.support.baseline_study import small_study


def test_scan_keeps_invalid_initials_and_all_safe_null_results():
    study = small_study()
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )
    config = NetworkBoundaryScan(
        branch_rating_factors=(1,),
        cluster_import_factors=(0.2, 1),
        power_factors=(0.9, 0.95),
        reactive_patterns=((-1,), (1,)),
        commands=(study.terminal,),
    )
    result = scan_network_boundary(study, frame, config)
    assert len(result.cases) == 8
    assert result.sampled_counterexamples == 0
    assert result.unknown_ac_cases == 0
    assert not result.safety_certified
    for row in result.cases:
        assert tuple(s.second for s in row.observations) == tuple(range(61))
        assert all(s.energy_mwh == pytest.approx(1.5) for s in row.observations)
        assert all(
            s.cluster_pf_mw == pytest.approx((1 - row.power_factor**2) ** 0.5)
            for s in row.observations
        )
        if row.cluster_import_factor == 0.2:
            assert row.initial_network_violated
            assert row.endpoint_check == "unknown"
            assert row.observations[0].cluster_import_mw == pytest.approx(-0.4)
        else:
            assert not row.initial_network_violated
            assert row.endpoint_check == row.full_check == "passed"
            assert not row.interior_network_violated


def test_scan_rejects_truncated_or_misaligned_axis():
    study = small_study()
    with pytest.raises(ValueError, match="cap"):
        NetworkBoundaryScan(
            reactive_patterns=((0,),), commands=(study.terminal,), max_cases=1
        )
    scan = NetworkBoundaryScan(reactive_patterns=((0, 0),), commands=(study.terminal,))
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )
    with pytest.raises(ValueError, match="axes"):
        scan_network_boundary(study, frame, scan)
    selected = scan.model_copy(
        update={"reactive_patterns": ((0,),), "reactive_resource_kinds": ("wind",)}
    )
    with pytest.raises(ValueError, match="selection is absent"):
        scan_network_boundary(study, frame, selected)


def test_unknown_ac_is_retained_in_every_case(monkeypatch):
    from oilfield_energy.workflows.baseline_study import boundary_scan

    study = small_study()
    frame = Frame(
        minute=0,
        states=tuple(r.initial for r in study.domain.regions),
        tasks=study.tasks,
        observed=study.observations[0],
    )
    config = NetworkBoundaryScan(
        branch_rating_factors=(1,),
        cluster_import_factors=(1,),
        power_factors=(0.95,),
        reactive_patterns=((0,),),
        commands=(study.terminal,),
    )

    def no_solution(*args):
        raise ValueError("independent Newton did not converge")

    monkeypatch.setattr(boundary_scan, "independent_ac_observation", no_solution)
    result = scan_network_boundary(study, frame, config)
    assert result.unknown_ac_cases == 1 and result.sampled_counterexamples == 0
    assert len(result.cases[0].observations) == 61
    assert all(
        s.ac_unknown and s.voltage_pu is None and s.cluster_import_mw is None
        for s in result.cases[0].observations
    )


def test_endpoint_ablation_is_not_blocked_by_near_zero_cost_voltage_limit():
    from oilfield_energy.modules.power_flow.contracts import PowerInterval as I
    from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain
    from tests.support.ac_envelope import network

    study = small_study()
    region = study.domain.regions[0]
    forecast = region.forecasts[0].model_copy(
        update={
            "load_p_mw": (I(low=0, high=0), I(low=1, high=1)),
            "load_q_mvar": (I(low=0, high=0), I(low=0.1, high=0.1)),
        }
    )
    region = region.model_copy(
        update={"network": network(), "forecasts": (forecast,) * 4}
    )
    domain = bind_cluster_domain(study.domain.model_copy(update={"regions": (region,)}))
    study = study.model_copy(
        update={"domain": domain, "observations": ((forecast,),) * 2}
    )
    frame = Frame(
        minute=0, states=(region.initial,), tasks=(), observed=study.observations[0]
    )
    scan = NetworkBoundaryScan(
        branch_rating_factors=(1,),
        cluster_import_factors=(1,),
        power_factors=(0.95,),
        reactive_patterns=((0,),),
        commands=(study.terminal,),
    )
    result = scan_network_boundary(study, frame, scan)
    assert result.cases[0].full_check == result.cases[0].endpoint_check == "passed"
    assert not result.cases[0].interior_network_violated
