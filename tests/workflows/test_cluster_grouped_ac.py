"""Native minute hulls preserve all command paths and fail back to detailed AC."""

import pytest

from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.modules.studies.contracts import (
    ExternalCycle,
    ExternalLoad,
    ExternalSample,
    SecondInputPolicy,
)
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    bind_cluster_domain,
)
from tests.support.cluster_safety import observed, safety_domain


def _traces(limit, *, spike=2.4, closing=2.1):
    domain = safety_domain(reserve=False)
    assert "group_native_ac" not in domain.policy.model_dump()
    domain = bind_cluster_domain(domain.model_copy(update={
        "policy": domain.policy.model_copy(update={"group_native_ac": True}),
        "import_limit_mw": limit,
    }))
    controller = ClusterSafetyController(domain)
    loads = observed(domain)
    cycles = []
    commands = []
    for i, (region, forecast) in enumerate(zip(domain.regions, loads, strict=True)):
        p = tuple(v.low for v in forecast.load_p_mw)
        q = tuple(v.low for v in forecast.load_q_mvar)
        base = ExternalSample(load_p_mw=p, load_q_mvar=q, available_mw=forecast.available_mw)
        samples = [base] * 61
        samples[5 + 8 * i] = base.model_copy(update={"load_p_mw": (0, spike, 0)})
        cycles.append(ExternalCycle(
            start_second=0, bus_ids=region.network.buses,
            resource_ids=tuple(r.resource_id for r in region.devices.resources),
            policy=SecondInputPolicy(), source="native_recipe", source_sha256="a" * 64,
            samples=tuple(samples), closing_load=ExternalLoad(load_p_mw=(0, closing, 0), load_q_mvar=q),
        ))
        commands.append(TubeCommand(p_mw=region.initial.p_mw, q_mvar=region.initial.q_mvar))
    args = (tuple(commands), loads, tuple(cycles))
    return controller._simulate(*args), controller._simulate(*args, individual=True)


def test_native_groups_include_interior_peak_and_distinct_closing_load():
    grouped, detail = _traces(20)
    for trace, original in zip(grouped, detail, strict=True):
        assert not trace.failure and trace.device == original.device
        assert trace.network[0] == original.network[0] and trace.network[-1] == original.network[-1]
        assert trace.closing_network == original.closing_network != trace.network[-1]
        assert [x.elapsed_seconds for x in trace.interval_network] == list(range(1, 61))
        assert all(item.pcc_p_mw.high >= 2.4 for item in trace.interval_network[:30])
        assert trace.interval_network != original.interval_network


def test_disjoint_peaks_trigger_synchronized_refinement_before_rejecting_joint_limit():
    grouped, detail = _traces(6.8)
    assert grouped == detail
    assert max(sum(s.pcc_p_mw.high for s in row) for row in zip(*(t.interval_network for t in detail))) < 6.8


@pytest.mark.parametrize("parameter", ["closing", "spike"])
def test_native_group_rechecks_unproven_load_on_either_side_of_a_switch(parameter):
    grouped, detail = _traces(20, **{parameter: 12})
    assert grouped == detail
    assert all(t.failure for t in grouped)
