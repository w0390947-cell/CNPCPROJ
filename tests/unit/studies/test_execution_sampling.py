"""Independent lossless-network values and honest non-certification."""

from oilfield_energy.modules.studies.api import sampled_energy_mwh, simulate_execution_path
from oilfield_energy.modules.studies.contracts import ExternalCycle, ExternalLoad, ExternalSample, SecondInputPolicy
from oilfield_energy.modules.power_flow.contracts import (
    EnvelopeBranch,
    PowerInterval as I,
)
from oilfield_energy.modules.resources.contracts import MultiDeviceModel, MultiDeviceState, TubeCommand
from tests.support.path_sampling import case, network


def test_billing_counts_only_import_and_counts_each_storage_direction():
    assert sampled_energy_mwh(-2, (3, -3), 0.25) == (0, 1.5)
    assert sampled_energy_mwh(2, (), 0.25) == (0.5, 0)


def test_second_network_values_match_independent_balance_and_refined_grid():
    model, initial, command = case()
    traces = [
        simulate_execution_path(
            model,
            initial,
            command,
            network(),
            (I(low=2, high=2),),
            (I(low=1, high=1),),
            start_seconds=120,
            context_id="lossless",
            step_seconds=h,
        )
        for h in (1, 0.5)
    ]
    for trace in traces:
        for metric in trace.network:
            assert metric.status == "certified"
            assert metric.pcc_p_mw.contains(3 - metric.elapsed_seconds / 30)
            assert metric.pcc_q_mvar.contains(1 - metric.elapsed_seconds / 120)
    assert traces[0].network == traces[1].network[::2]


def test_unproven_network_is_not_reported_as_safe_or_zero():
    model, initial, command = case()
    trace = simulate_execution_path(
        model,
        initial,
        command,
        network(),
        (I(low=20, high=20),),
        (I(low=1, high=1),),
        start_seconds=0,
        context_id="overloaded",
        step_seconds=60,
    )
    assert all(m.status == "unproven" and m.reason for m in trace.network)


def test_sampled_balance_keeps_opposite_bus_load_changes_correlated():
    grid = network().model_copy(update={
        "buses": ("pcc", "end"), "shunt_q_mvar": (0, 0), "pf_min": 0.95,
        "branches": (EnvelopeBranch(parent=0, child=1, r_pu=0, x_pu=0, tap=1, rating_mva=5),),
    })
    model = MultiDeviceModel(
        resources=(), storages=(), alpha_q=1, aggregate_q_ramp_mvar=0,
        step_minutes=1, context_id="shared-affine-load",
    )
    start = ExternalSample(load_p_mw=(0.2, 0.8), load_q_mvar=(0.1, 0.1), available_mw=())
    end = start.model_copy(update={"load_p_mw": (0.8, 0.2)})
    external = ExternalCycle(
        version="external-cycle-v2", start_second=0, bus_ids=grid.buses, resource_ids=(),
        policy=SecondInputPolicy(step_seconds=10), source="native_recipe",
        source_sha256="0" * 64, samples=(start, *(end,) * 6),
    )
    trace = simulate_execution_path(
        model, MultiDeviceState(p_mw=(), q_mvar=(), storage_energy_mwh={}),
        TubeCommand(p_mw=(), q_mvar=()), grid,
        tuple(I(low=p, high=p) for p in start.load_p_mw),
        tuple(I(low=q, high=q) for q in start.load_q_mvar),
        start_seconds=0, context_id=model.context_id, external=external,
    )
    assert not trace.failure
    assert all(trace.interval_certified)
    first = trace.interval_network[0]
    assert first.pcc_p_mw is not None
    assert 0.99 < first.pcc_p_mw.low <= first.pcc_p_mw.high < 1.01


def test_opening_overload_fails_safety_even_when_closing_tracking_point_is_safe():
    model, initial, command = case()
    start = ExternalSample(load_p_mw=(2,), load_q_mvar=(1,), available_mw=(4,))
    opening = start.model_copy(update={"load_p_mw": (20,)})
    external = ExternalCycle(
        version="external-cycle-v2", start_second=0, bus_ids=("b",), resource_ids=("pcs",),
        policy=SecondInputPolicy(step_seconds=10), source="captured_profile_with_native_variation",
        source_sha256="test", samples=(start,) * 6 + (opening,),
        closing_load=ExternalLoad(load_p_mw=(2,), load_q_mvar=(1,)),
    )
    trace = simulate_execution_path(model, initial, command, network(), (I(low=2, high=2),), (I(low=1, high=1),),
                                    start_seconds=0, context_id="handover", external=external)
    assert trace.tracking_endpoint.status == "certified" and all(trace.interval_certified)
    assert trace.tracking_endpoint.pcc_p_mw == I(low=1, high=1)
    assert trace.tracking_endpoint.pcc_q_mvar == I(low=0.5, high=0.5)
    assert trace.network[-1].status == "unproven" and trace.network[-1].reason in trace.failure


def test_receiving_scope_checks_both_sides_of_the_native_boundary():
    grid = network().model_copy(update={
        "buses": ("pcc", "b"), "shunt_q_mvar": (0, 0),
        "branches": (EnvelopeBranch(parent=0, child=1, r_pu=0, x_pu=0, tap=1, rating_mva=5),),
    })
    model, initial, command = case()
    before = ExternalSample(load_p_mw=(2, 2), load_q_mvar=(0, 1), available_mw=(4,))
    after = before.model_copy(update={"load_p_mw": (2, 0.25)})
    external = ExternalCycle(
        version="external-cycle-v2", start_second=0, bus_ids=grid.buses, resource_ids=("pcs",),
        policy=SecondInputPolicy(step_seconds=10), source="captured_profile_with_native_variation",
        source_sha256="test", samples=(before,) * 6 + (after,),
        closing_load=ExternalLoad(load_p_mw=before.load_p_mw, load_q_mvar=before.load_q_mvar),
    )
    trace = simulate_execution_path(
        model, initial, command, grid,
        (I(low=2, high=2),) * 2, (I(low=0, high=0), I(low=1, high=1)),
        start_seconds=0, context_id="receiving-switch", external=external, receiving_branches=(0,),
    )
    assert all(trace.interval_certified)
    opening_pcc = trace.network[-1].pcc_p_mw
    assert opening_pcc is not None and opening_pcc.contains(1.25) and opening_pcc.low > 1
    assert trace.feeder_receiving_lower_mw == {0: -0.75}
    assert trace.failure == "receiving direction unproven for feeder 0 at 60s"
