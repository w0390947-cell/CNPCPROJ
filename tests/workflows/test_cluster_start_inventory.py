"""A loss comparison must not value the depletion of an unrestricted battery as savings."""

import pytest

from oilfield_energy.bootstrap.adapters.cluster_finite_plan import _inventory_matched_ports
from oilfield_energy.bootstrap.adapters.single_interval import IntervalNumericalPorts
from oilfield_energy.modules.dispatch.contracts import IntervalDispatchInput, IntervalStorage
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceState
from oilfield_energy.workflows.cluster_execution.contracts import ClusterContinuation
from tests.workflows.test_single_paced_energy import _domain


@pytest.mark.parametrize("configured", [None, 1.4])
def test_loss_backup_anchors_to_retained_energy_only_for_uncommitted_storage(configured):
    domain = _domain(pace=False)
    device = IntervalStorage("pcs", "1", 1, 0.2, 1.8, 1, 0.95, 0.95, terminal_mwh=configured)
    inputs = IntervalDispatchInput(
        buses=domain.network.buses, pcc="0", base_mva=10, branches=(), storage=(device,),
        renewables=(), p_load_mw=((0, 1.5),), q_load_mvar=((0, 0),), purchase_price=(400,),
        step_minutes=6, min_voltage_pu=0.95, max_voltage_pu=1.05, pcc_max_mw=5,
        min_power_factor=0.9, storage_throughput_price=12, solver_seconds=10,
        terminal_energy_tolerance_mwh=1e-6,
    )
    port = IntervalNumericalPorts(domain=domain, inputs=inputs, region="A")
    box = point_box(MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={"pcs": 1.15}))
    retained = ClusterContinuation.model_construct(commands=((),) * 6, terminal=(box,))
    targets = {} if configured is None else {6: {"A": {"pcs": (1.399999, 1.400001)}}}
    matched, = _inventory_matched_ports((port,), retained, targets)
    expected = 1.15 if configured is None else configured
    assert matched.inputs.storage[0].terminal_mwh == expected
    assert targets[6]["A"]["pcs"] == pytest.approx((expected - 1e-6, expected + 1e-6), abs=1e-12)
    assert port.inputs.storage[0].terminal_mwh == configured
