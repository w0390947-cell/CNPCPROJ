"""Production input routing and failure packaging, without an optimizer mock."""

import pytest

from oilfield_energy.bootstrap.adapters.project_dataset import (
    build_synthetic_case,
    plant_inputs_by_region,
)
from oilfield_energy.bootstrap.adapters.cluster_safety import (
    build_cluster_safety_domain,
    ClusterSafetyPort,
)
from oilfield_energy.bootstrap.adapters.cluster_execution import _execution_inputs
from oilfield_energy.modules.control.contracts import DynamicTrackingPolicy
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.contracts import (
    ExecutionPolicy,
    ClusterSafetyPolicy,
)
from tests.support.cluster_safety import safety_domain, observed
from tests.support.reserve_case import stationary_reserve_case
from tests.support.external_inputs import cluster_external


def test_packaged_inputs_are_native_reproducible_and_dark_at_night():
    case = build_synthetic_case(profile_kind="intraday")
    policy = ExecutionPolicy(
        cluster_safety=ClusterSafetyPolicy(), dynamic_tracking=DynamicTrackingPolicy()
    )
    d = build_cluster_safety_domain(case, policy, True)
    plants = plant_inputs_by_region()
    for r in d.regions:
        plant = plants[r.region]
        assert plant.native_recipe_json is not None
        first = generate_external_cycle(plant, r.devices, r.network.buses, 0)
        next_cycle = generate_external_cycle(plant, r.devices, r.network.buses, 1)
        assert first.source == "native_recipe"
        assert first.samples[-1] == next_cycle.samples[0]
        assert first == generate_external_cycle(plant, r.devices, r.network.buses, 0)
        assert first != generate_external_cycle(
            plant, r.devices, r.network.buses, 0, policy=SecondInputPolicy(seed=1)
        )
        assert all(
            s.available_mw[i] == 0
            for s in first.samples
            for i, x in enumerate(r.devices.resources)
            if x.kind == "pv"
        )
        assert all(
            0 <= s.available_mw[i] <= x.p.high
            for s in first.samples
            for i, x in enumerate(r.devices.resources)
            if x.kind in ("wind", "pv")
        )
        # Native PV remains continuous at sunrise; no additive-noise jump.
        before = generate_external_cycle(plant, r.devices, r.network.buses, 359)
        dawn = generate_external_cycle(plant, r.devices, r.network.buses, 360)
        assert before.samples[-1] == dawn.samples[0]
        assert all(
            s.available_mw[i] <= x.p.high * 0.001
            for s in dawn.samples
            for i, x in enumerate(r.devices.resources)
            if x.kind == "pv"
        )


def test_failed_cluster_cycle_remains_serializable_with_missing_chart_points(
    monkeypatch,
):
    case = stationary_reserve_case()
    d = safety_domain(reserve=False)
    _, plants = _execution_inputs(case, False, [])
    policy = ExecutionPolicy(
        cluster_safety=ClusterSafetyPolicy(), dynamic_tracking=DynamicTrackingPolicy()
    )
    port = ClusterSafetyPort(case, policy, True, plants, domain=d)
    actual = cluster_external(d, observed(d), load_factor=20)
    monkeypatch.setattr(port, "external", lambda minute: actual)
    with pytest.raises(ValueError, match="external continuation"):
        port.advance()
    assert len(port.evidence().steps) == 1
    assert port.evidence().steps[0].simulation[0].external == actual[0]
    for r in d.regions:
        summary = port.minute_evidence(r.region, 1)
        assert summary.status != "passed" and summary.time_minutes == ()
        assert summary.model_validate_json(summary.model_dump_json()) == summary
