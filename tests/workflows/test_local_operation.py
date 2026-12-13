"""Causal field rules and AC accounting through the ordinary simulation service."""

from datetime import datetime
from math import acos, tan

import pytest

from oilfield_energy.bootstrap.adapters import simulation_fleet
from oilfield_energy import service
from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import ClusterFleetProfile
from oilfield_energy.bootstrap.adapters.inventory_fleet import (
    InventoryBaseline,
    prepare_inventory_baseline,
)
from oilfield_energy.bootstrap.adapters.single_fleet_input import FleetProfile
from oilfield_energy.bootstrap.adapters.local_operation import prepare_local_region
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.modules.studies.contracts import DisturbanceSettings
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import EnvelopeBranch, PowerInterval, RadialEnvelope
from oilfield_energy.modules.resources.contracts import MultiDeviceModel, TubeResource
from oilfield_energy.workflows.research_case.contracts import LocalOperatingRules, StorageEnergyEvent
from oilfield_energy.workflows.research_case.contracts_fleet import ProfileSvg, SvgPowerFactorControl
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkInventory
from oilfield_energy.workflows.research_case.local_pv import LocalPvController
from oilfield_energy.workflows.research_case.local_svg import LocalSvgController
from tests.support.network_inventory import catalog


@pytest.mark.parametrize(
    ("bus", "rating", "meter_source", "expected", "status"),
    [
        ("low", 5, "transformer", 3 - 5 * tan(acos(0.95)), "met"),
        ("low", 1, "transformer", 1, "limited"),
        ("upstream", 5, "transformer", 0, "not_met"),
        ("low", 5, "unavailable", 0, "unmeasured"),
    ],
)
def test_svg_controls_the_measured_terminal_within_capacity(bus, rating, meter_source, expected, status):
    network = RadialEnvelope(
        network_id="transformer", buses=("upstream", "low"), slack=0, base_mva=10,
        slack_voltage_pu=1, shunt_q_mvar=(0, 0), voltage_min_pu=0.9, voltage_max_pu=1.1,
        pcc_min_mw=0, pcc_max_mw=20, pf_min=0.9,
        branches=(EnvelopeBranch(parent=0, child=1, tap=1, r_pu=0.01, x_pu=0.03, rating_mva=20),),
    )
    device = TubeResource(
        resource_id="svg", bus=bus, kind="svg", s_mva=rating, alpha_p=1, ramp_p_mw=0,
        p=PowerInterval(low=0, high=0), q=PowerInterval(low=-rating, high=rating),
    )
    model = MultiDeviceModel(
        resources=(device,), storages=(), context_id="transformer", step_minutes=1,
        alpha_q=1, aggregate_q_ramp_mvar=10,
    )
    location = {} if meter_source == "unavailable" else {"branch_id": "T1", "bus_id": "low"}
    record = ProfileSvg(
        id="svg", bus=bus, s_mva=rating, low_mvar=-rating, high_mvar=rating, startup_mvar=0,
        power_factor_control=SvgPowerFactorControl(target=0.95, meter_source=meter_source, **location),
    )
    controller = LocalSvgController(network, model, (record,), ("T1",))
    output, (q,), readings = controller.adjust(
        lambda p, q: radial_point_observation(network, p, q, branch_powers=True),
        (0, 5), (0, 3), (0,),
    )
    assert q == pytest.approx(expected, abs=1e-6)
    assert readings["svg"].status == status
    if status == "unmeasured":
        assert readings["svg"].power_factor is None
    else:
        assert readings["svg"].meter_p_mw == pytest.approx(5)
        assert readings["svg"].meter_q_mvar == pytest.approx(output.receiving_q_mvar[0])


def test_risk_history_and_recovery_use_observations():
    ctrl = LocalPvController(
        LocalOperatingRules(), rated=5, peak_load=10, import_limit=12
    )
    for minute, received in enumerate((0, 2, 0, 2)):
        assert ctrl.decide(minute, received, 3).cap_mw == 5
    cut = ctrl.decide(4, 0, 3)
    assert cut.action == "curtail" and cut.cap_mw == pytest.approx(3 - cut.safety_mw)
    for minute in (5, 6):
        assert ctrl.decide(minute, 2, 3).cap_mw == cut.cap_mw
    assert (
        ctrl.decide(7, 2, 1).cap_mw == cut.cap_mw
    )  # a weather dip cannot release an owned cap
    released = ctrl.decide(8, 2, 3)
    assert released.action == "restore"
    assert released.cap_mw - cut.cap_mw == pytest.approx((3 - cut.cap_mw) / 4)
    for minute in range(9, 15):
        ctrl.decide(minute, 2, 3)
    # Compare to the measurement 15 minutes earlier (at minute 1).
    ctrl.decide(15, 2, 3)
    assert ctrl.decide(16, -0.2, 3).action == "emergency"


def test_local_fleets_share_clock_without_invoking_optimizers(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("a rule-driven case invoked an optimizer")

    monkeypatch.setattr(simulation_fleet, "execute_fleet", forbidden)
    monkeypatch.setattr(simulation_fleet, "execute_cluster_profiles", forbidden)
    pack = NetworkInventory.model_validate(catalog())
    start = InventoryBaseline(
        datetime.fromisoformat("2026-10-01T13:00:00+08:00"), periods=2
    )
    members = []
    for region in pack.regions:
        region, study = prepare_inventory_baseline(region, start)
        schedule = {d.id: (0.2, -0.1) for d in study.storage}
        study = study.model_copy(
            update={"local_rules": LocalOperatingRules(storage_schedule_mw=schedule)}
        )
        events = tuple(
            StorageEnergyEvent(
                event_id=f"target-{device.id}", event_type="storage_energy_target",
                target=region.id, device_id=device.id, deadline_minute=5,
                target_mwh=device.minimum_mwh, tolerance_mwh=0.001,
            )
            for device in study.storage
        )
        members.append((region.id.upper(), FleetProfile(study, region, "a" * 64, storage_energy_events=events)))
    request = service.ResearchSimulationRequest(
        region="A",
        steps=2,
        sample_step_seconds=10,
        disturbance=DisturbanceSettings(load_fraction=0, renewable_fraction=0),
    )
    single = service.run_simulation(request, input_case=members[0][1])
    cluster = ClusterFleetProfile(tuple(members), 20, 0.95, None, "b" * 64, tie_names=("A–B",))
    joint = service.run_simulation(
        service.ResearchSimulationRequest.model_validate(
            {**request.model_dump(), "scenario_type": "cluster_coordination"}
        ),
        input_case=cluster,
    )
    assert single.local_operation and joint.local_operation
    for result in (single, joint):
        assert result.executive_summary.headline == "现行运行已完成，存在越限"
        assert result.executive_summary.assessment_status == "not_applicable"
        assert not result.executive_summary.overall_passed
        assert result.validation_items == []
        assert result.storage_energy_event_results
        assert any(row.status == "missed" for row in result.storage_energy_event_results)
    assert joint.local_operation.cluster_pcc_limits.max_import_mw == 20
    assert joint.local_operation.cluster_pcc_limits.min_power_factor == 0.95
    limits = single.local_operation.limits_by_region["A"]
    assert limits.max_import_mw == members[0][1].study.pcc_max_mw
    assert limits.min_power_factor == members[0][1].study.min_power_factor
    assert single.local_operation.regions["A"] == joint.local_operation.regions["A"]
    assert single.metadata.formulation == "local_operating_rules" and not single.solver
    assert single.topology_nodes and joint.topology_nodes
    rows = single.local_operation.regions["A"]
    assert len(rows) == 30 and not single.local_operation.failure
    assert single.execution_bill.metered_minutes == 30 and joint.execution_bill is None
    assert single.execution_bill.full_period_purchased_mwh == pytest.approx(sum(row.purchased_mwh for row in rows))
    assert single.execution_bill.full_period_cost_cny == pytest.approx(
        sum(row.purchase_cost_cny + row.throughput_cost_cny for row in rows))
    assert any("并网点受电" in r.violations for r in rows)
    assert any(r.decision.action == "curtail" for r in rows)
    for device in members[0][1].study.storage:
        assert rows[-1].storage_mwh[device.id] == pytest.approx(
            device.initial_mwh
            - 0.2 * 0.25 / device.eta_discharge
            + 0.1 * 0.25 * device.eta_charge
        )
    for minute, row in enumerate(rows):
        assert row.purchase_cost_cny == pytest.approx(
            row.purchased_mwh * members[0][1].study.purchase_price[minute // 15]
        )
    assert (
        service.SimulationResult.model_validate_json(joint.model_dump_json()) == joint
    )


def test_daily_storage_clock_crosses_beijing_midnight_and_records_clipped_target():
    region = NetworkInventory.model_validate(catalog()).regions[0]
    region, study = prepare_inventory_baseline(
        region,
        InventoryBaseline(
            datetime.fromisoformat("2026-10-01T15:55:00+00:00"), periods=2
        ),
    )
    battery = study.storage[0]
    day = (-0.25,) + (0.0,) * 94 + (0.5,)
    rules = LocalOperatingRules(
        storage_schedule_clock="daily_utc_plus_8", storage_schedule_mw={battery.id: day}
    )
    study = type(study).model_validate(
        {
            **study.model_dump(),
            "local_rules": rules,
            "storage": (
                battery.model_copy(update={"initial_mwh": battery.minimum_mwh}),
                *study.storage[1:],
            ),
        }
    )
    member, _, _ = prepare_local_region(
        FleetProfile(study, region, "a" * 64),
        "A",
        SecondInputPolicy(step_seconds=10),
        cluster=False,
    )
    rows = [member.minute(i)[0] for i in range(21)]
    assert [r.storage_target_mw[battery.id] for r in rows] == pytest.approx(
        [0.5] * 5 + [-0.25] * 15 + [0.0]
    )
    assert [r.device_p_mw[battery.id] for r in rows] == pytest.approx(
        [0.0] * 5 + [-0.25] * 15 + [0.0]
    )
    assert rows[-1].storage_mwh[battery.id] == pytest.approx(
        battery.minimum_mwh + 0.25 * 0.25 * battery.eta_charge
    )
    with pytest.raises(ValueError, match="储能运行表"):
        type(study).model_validate(
            {
                **study.model_dump(),
                "local_rules": rules.model_copy(
                    update={"storage_schedule_mw": {battery.id: day[:-1]}}
                ),
            }
        )
