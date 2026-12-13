"""Native inputs are consumed causally; failed recertification retains execution."""

import pytest
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import (
    ExternalCycle,
    ExternalSample,
    RandomExecutionEvent,
    RenewableExecutionEvent,
    SecondInputPolicy,
)
from oilfield_energy.modules.control.contracts import PlantInputs, BusSeries
from oilfield_energy.modules.resources.contracts import TubeState, TubeCommand
from oilfield_energy.modules.power_flow.contracts import PowerInterval as I
from oilfield_energy.workflows.single_execution.api import (
    UnifiedSingleController,
    verify_unified_execution,
)
from oilfield_energy.workflows.single_execution.contracts import (
    UnifiedDomain,
    SingleResearchPolicy,
    SingleForecastEnvelope,
    BoundedBusLoad,
    UnifiedExecution,
    FirmGeneration,
)
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    replay_cluster_safety,
)
from tests.support.path_sampling import case, network
from tests.support.path_sampling import renewable_case
from tests.support.cluster_safety import safety_domain, observed
from tests.support.external_inputs import cluster_external
from datetime import datetime, timezone


def cycle(start=0, load=2.0):
    return ExternalCycle(
        start_second=start,
        bus_ids=("b",),
        resource_ids=("pcs",),
        policy=SecondInputPolicy(),
        source="captured_profile_with_native_variation",
        source_sha256="test",
        samples=tuple(
            ExternalSample(
                load_p_mw=(load if k >= 20 else 2.0,),
                load_q_mvar=(1.0,),
                available_mw=(4.0,),
            )
            for k in range(61)
        ),
    )


def test_native_generator_is_continuous_bounded_and_reproducible():
    model, _, _ = case()
    plant = PlantInputs(
        start=datetime(2026, 1, 1, tzinfo=timezone.utc),
        step_minutes=1,
        load_p=(BusSeries(bus_id="b", values=(2.0,) * 4),),
        load_q=(BusSeries(bus_id="b", values=(1.0,) * 4),),
        wind_available=(),
        pv_available=(),
    )
    first = generate_external_cycle(plant, model, ("b",), 0)
    reseeded = SecondInputPolicy(seed=12345)
    assert generate_external_cycle(plant, model, ("b",), 0, policy=reseeded).samples != first.samples
    shifted = SecondInputPolicy(correlation_seconds=17)
    other = generate_external_cycle(plant, model, ("b",), 0, policy=shifted)
    assert other.samples[0] == first.samples[0]
    assert other.samples[17].load_p_mw == first.samples[30].load_p_mw
    assert other.samples[18] != first.samples[18]
    independent = SecondInputPolicy(common_fraction=0)
    a, b = (generate_external_cycle(plant, model, ("b",), 0, region=name, policy=independent)
            for name in ("A", "B"))
    assert a.source_sha256 != b.source_sha256 and a.samples != b.samples
    common = SecondInputPolicy(common_fraction=1)
    assert (generate_external_cycle(plant, model, ("b",), 0, region="A", policy=common).samples
            == generate_external_cycle(plant, model, ("b",), 0, region="B", policy=common).samples)
    for stride in (5, 10):
        coarse = generate_external_cycle(plant, model, ("b",), 0, policy=SecondInputPolicy(step_seconds=stride))
        assert coarse.samples == first.samples[::stride]
    second = generate_external_cycle(plant, model, ("b",), 1)
    assert first == generate_external_cycle(plant, model, ("b",), 0)
    assert first.samples[-1] == second.samples[0]
    assert len({s.load_p_mw for s in first.samples}) > 10
    assert all(1.996 <= s.load_p_mw[0] <= 2.004 for s in first.samples)
    assert (
        max(
            abs(a.load_p_mw[0] - b.load_p_mw[0])
            for a, b in zip(first.samples, first.samples[1:])
        )
        <= 0.008 / 30 + 1e-12
    )


def test_scheduled_renewable_changes_apply_at_exact_samples_and_target_devices():
    model, _, _ = renewable_case()
    wind = model.resources[0]
    pv = wind.model_copy(update={"kind": "pv", "resource_id": "pv1"})
    model = model.model_copy(update={
        "resources": (*model.resources, pv, pv.model_copy(update={"resource_id": "pv2"})),
    })
    plant = PlantInputs(
        start=datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
        step_minutes=15,
        load_p=(BusSeries(bus_id="b", values=(4.0,)),),
        load_q=(BusSeries(bus_id="b", values=(1.0,)),),
        wind_available=(BusSeries(bus_id="b", values=(2.0,)),),
        pv_available=(BusSeries(bus_id="b", values=(2.0,)),),
    )
    policy = SecondInputPolicy(load_fraction=0, renewable_fraction=0)
    baseline = generate_external_cycle(
        plant, model, ("b",), 0, policy=policy,
        availability_by_id={"wind": (2.0,), "pv1": (1.0,), "pv2": (1.0,)},
    )
    events = (
        RenewableExecutionEvent(event_id="pv-spike", event_type="pv_surge", target="SC",
            start_second=23, end_second=31, device_id="pv1", magnitude=5),
        RenewableExecutionEvent(event_id="pv-lull", event_type="pv_drop", target="SC",
            start_second=26, end_second=28, magnitude=0.25),
        RenewableExecutionEvent(event_id="wind-lull", event_type="wind_drop", target="SC",
            start_second=29, end_second=35, magnitude=0),
        RenewableExecutionEvent(event_id="wind-spike", event_type="wind_surge", target="SC",
            start_second=36, end_second=39, magnitude=2),
    )
    changed = generate_external_cycle(
        plant, model, ("b",), 0, policy=policy, execution_events=events,
        availability_by_id={"wind": (2.0,), "pv1": (1.0,), "pv2": (1.0,)},
    )
    assert changed.samples[:23] == baseline.samples[:23]
    assert changed.samples[23].available_mw[-2:] == (min(wind.p.high, 5), 1)
    assert changed.samples[26].available_mw[-2:] == (min(wind.p.high, 1.25), 0.25)
    assert changed.samples[29].available_mw[0] == 0
    assert changed.samples[35].available_mw == baseline.samples[35].available_mw
    assert changed.samples[36].available_mw[0] == min(wind.p.high, 4)
    assert changed.samples[39:] == baseline.samples[39:]
    assert set(changed.event_ids) == {event.event_id for event in events}
    assert changed.source_sha256 != baseline.source_sha256


@pytest.mark.parametrize("hold", [False, True])
@pytest.mark.parametrize("stride", [1, 5, 10])
def test_closing_load_uses_outgoing_regime_at_exact_endpoint(hold, stride):
    model, _, _ = case()
    plant = PlantInputs(
        start=datetime(2026, 1, 1, tzinfo=timezone.utc), step_minutes=1,
        load_p=(BusSeries(bus_id="b", values=(2, 4)),), load_q=(BusSeries(bus_id="b", values=(1, 2)),),
        wind_available=(), pv_available=(),
    )
    event = RandomExecutionEvent(event_type="random_disturbance", event_id="quiet", target="A",
        start_second=20, end_second=60, seed=1, correlation_seconds=9, load_fraction=0)
    policy = SecondInputPolicy(step_seconds=stride, load_fraction=0.02)

    def generate(minute, events=()):
        return generate_external_cycle(plant, model, ("b",), minute, policy=policy,
            execution_events=events, hold_baseline=hold, record_closing_load=True)

    outgoing = generate(0, (event,))
    assert outgoing.closing_load.load_p_mw == ((2,) if hold else (4,))
    assert outgoing.closing_load.load_q_mvar == ((1,) if hold else (2,))
    assert outgoing.samples[-1] == generate(1).samples[0] == generate(0).samples[-1]
    if not hold:
        assert generate(0).closing_load is None
    else:
        # Background noise is continuous across the step even as the baseline doubles.
        assert generate(0).closing_load.load_p_mw[0] * 2 == outgoing.samples[-1].load_p_mw[0]


def test_scheduled_noise_overrides_only_declared_channels_and_reuses_background():
    model, _, _ = renewable_case()
    pv = model.resources[0].model_copy(update={"kind": "pv", "resource_id": "pv"})
    model = model.model_copy(update={"resources": (*model.resources, pv)})
    plant = PlantInputs(
        start=datetime(2026, 1, 1, 8, tzinfo=timezone.utc), step_minutes=15,
        load_p=(BusSeries(bus_id="b", values=(4.0,)),),
        load_q=(BusSeries(bus_id="b", values=(1.0,)),),
        wind_available=(BusSeries(bus_id="b", values=(1.0,)),),
        pv_available=(BusSeries(bus_id="b", values=(1.0,)),),
    )
    background = SecondInputPolicy(seed=11, load_fraction=0.01, renewable_fraction=0.1)
    event = RandomExecutionEvent(event_type="random_disturbance", event_id="jitter", target="SC",
        start_second=20, end_second=40, seed=89, correlation_seconds=9, load_fraction=0.1, wind_fraction=0)

    def sample(policy, events=()):
        return generate_external_cycle(
            plant, model, ("b",), 0, policy=policy, execution_events=events,
            availability_by_id={"wind": (1.0,), "pv": (1.0,)},
        )

    nominal = sample(background)
    expected = sample(background.model_copy(update={"seed": 89, "correlation_seconds": 9, "load_fraction": 0.1}))
    actual = sample(background, (event,))
    assert actual == sample(background, (event,))
    assert actual.samples[:20] == nominal.samples[:20]
    assert actual.samples[40:] == nominal.samples[40:]
    assert actual.samples[20] != nominal.samples[20]
    for second in range(20, 40):
        row = actual.samples[second]
        assert (row.load_p_mw, row.load_q_mvar) == (expected.samples[second].load_p_mw, expected.samples[second].load_q_mvar)
        assert row.available_mw[0] == 1
        assert row.available_mw[-1] == nominal.samples[second].available_mw[-1]


@pytest.mark.parametrize(
    "load,bounded,recover,expected_status",
    [(2.01, False, True, "passed"), (2.06, False, True, "passed"), (1.0, False, True, "unproven"),
     (20.0, False, True, "unproven"), (2.25, False, True, "assumption_violated"),
     (2.01, True, True, "passed"), (2.06, True, True, "passed"),
     (2.06, True, False, "assumption_violated"), (20.0, False, False, "assumption_violated")],
)
def test_single_actual_cycle_is_saved_before_stop_and_replayed(load, bounded, recover, expected_status):
    model, _, _ = case()
    initial = TubeState(p_mw=(0,), q_mvar=(0,), energy_mwh=5)
    forecast = SingleForecastEnvelope(
        loads=(
            BoundedBusLoad(
                bus="b", p_mw=I(low=1.9, high=2.1), q_mvar=I(low=0.9, high=1.1)
            ),
        ),
        generation=(),
    )
    d = UnifiedDomain(
        research=SingleResearchPolicy(
            within_step_disturbance="bounded_load_change" if bounded else "zero_order_hold",
            recertify_forecast_excursions=recover,
        ),
        network=network(),
        devices=model,
        forecasts=(forecast,) * 30,
        load_changes=(
            (BoundedBusLoad(bus="b", p_mw=I(low=-0.02, high=0.02), q_mvar=I(low=0, high=0)),),
        ) * 30 if bounded else (),
        terminal_command=TubeCommand(p_mw=(0,), q_mvar=(0,)),
        p_band_mw=0.05,
        q_band_mvar=0.05,
        response_steps=10,
        context_id="seconds",
    )
    c = UnifiedSingleController(d, initial)
    obs = SingleForecastEnvelope(
        loads=(
            BoundedBusLoad(bus="b", p_mw=I(low=2, high=2), q_mvar=I(low=1, high=1)),
        ),
        generation=(),
    )
    external = cycle(load=load)
    if load == 1:
        # Both operating points satisfy PF. The P/Q box on the transition
        # between them is too wide to certify. The final sample recovers.
        external = external.model_copy(update={"samples": tuple(
            sample.model_copy(update={"load_q_mvar": (0.5,)}) if 20 <= i < 40 else external.samples[0]
            for i, sample in enumerate(external.samples)
        )})
    row = c.advance(
        obs,
        context_id=d.context_id,
        target=(2, 1),
        proposal=None,
        external=external,
    )
    failed = expected_status != "passed"
    assert len(c.steps) == 1 and bool(c.failure) == failed
    assert row.simulation.external == external
    assert row.external_continuation == ("unproven" if failed else "certified")
    if load == 2.06:
        assert not row.tracking_certified  # Safe continuation is not target delivery.
    if recover and load == 20:
        assert row.simulation.failure and row.simulation.failure in row.external_failure
        assert row.first_forecast_excursion.second == 20
    if load == 1:
        assert all(s.status == "certified" for s in row.simulation.network)
        assert not all(row.simulation.interval_certified)
        assert "interval ending at 20" in row.external_failure
        assert len(c.plans) == 1
    if not recover:
        assert "recertify_forecast_excursions" not in d.research.model_dump()
        assert "first_forecast_excursion" not in row.model_dump()
    evidence = UnifiedExecution(
        domain=d,
        initial=initial,
        status=expected_status,
        assess_all_windows=recover,
        reason=c.failure,
        requested_steps=1,
        steps=tuple(c.steps),
        plans=tuple(c.plans),
        terminal_proof_digest=c.terminal_proof_digest,
        tracking_status="not_assessed",
    )
    verify_unified_execution(evidence)
    if failed:
        with pytest.raises(ValueError, match="external continuation"):
            c.advance(obs, context_id=d.context_id, target=(2, 1), proposal=None)


@pytest.mark.parametrize("stride", [1, 5, 10])
def test_cluster_external_cycle_recertifies_without_resetting_clock(stride):
    d = safety_domain(reserve=False)
    c = ClusterSafetyController(d)
    obs = observed(d)
    external = tuple(
        ExternalCycle(
            start_second=0,
            version="external-cycle-v1" if stride == 1 else "external-cycle-v2",
            bus_ids=r.network.buses,
            resource_ids=tuple(x.resource_id for x in r.devices.resources),
            policy=SecondInputPolicy(step_seconds=stride),
            source="captured_profile_with_native_variation",
            source_sha256="test",
            samples=(
                ExternalSample(
                    load_p_mw=tuple(x.low for x in o.load_p_mw),
                    load_q_mvar=tuple(x.low for x in o.load_q_mvar),
                    available_mw=o.available_mw,
                ),
            )
            * (60 // stride + 1),
        )
        for r, o in zip(d.regions, obs, strict=True)
    )
    row = c.advance(obs, None, external=external)
    assert row.external_continuation == "certified"
    assert all(len(t.interval_network) == 60 // stride for t in row.simulation)
    assert c.minute == 1 and c.plan.start_minute == 0
    assert replay_cluster_safety(c.evidence()) == 1


@pytest.mark.parametrize("stride", [1, 5, 10])
def test_single_resource_shortfall_commits_actual_state_and_recertifies(stride):
    model, initial, _ = renewable_case()
    forecast = SingleForecastEnvelope(
        loads=(
            BoundedBusLoad(
                bus="b", p_mw=I(low=3.9, high=4.1), q_mvar=I(low=0.9, high=1.1)
            ),
        ),
        generation=(FirmGeneration(resource_id="wind", minimum_available_mw=2),),
    )
    d = UnifiedDomain(
        research=SingleResearchPolicy(recertify_forecast_excursions=True),
        network=network(),
        devices=model,
        forecasts=(forecast,) * 30,
        terminal_command=TubeCommand(p_mw=(0, 0), q_mvar=(0, 0)),
        p_band_mw=0.05,
        q_band_mvar=0.05,
        response_steps=10,
        context_id="limited-single",
    )
    c = UnifiedSingleController(d, initial)
    obs = forecast.model_copy(
        update={
            "loads": (
                BoundedBusLoad(bus="b", p_mw=I(low=4, high=4), q_mvar=I(low=1, high=1)),
            )
        }
    )
    ext = ExternalCycle(
        version="external-cycle-v1" if stride == 1 else "external-cycle-v2",
        start_second=0,
        bus_ids=("b",),
        resource_ids=("wind", "pcs"),
        policy=SecondInputPolicy(step_seconds=stride),
        source="captured_profile_with_native_variation",
        source_sha256="test",
        samples=tuple(
            ExternalSample(
                load_p_mw=(4,),
                load_q_mvar=(1,),
                available_mw=(0.2 if 20 <= k < 30 else 2, 4),
            )
            for k in range(0, 61, stride)
        ),
    )
    row = c.advance(
        obs, context_id=d.context_id, target=(3, 1), proposal=None, external=ext
    )
    assert [s.elapsed_seconds for s in row.simulation.network] == list(range(0, 61, stride))
    drops = [x for x in row.simulation.device.interventions if x.cause == "availability"]
    assert drops[0].elapsed_seconds == 20
    assert row.simulation.device.interventions
    assert row.after != row.cycle_evidence.predicted_endpoint
    assert row.after == c.state
    assert c.expected.energy_mwh.low == row.after.energy_mwh
    assert row.external_continuation == "certified", c.failure
    assert c.deadline == 10 and c.plans[-1].start_step == 1
    normal = UnifiedSingleController(d, initial).advance(
        obs, context_id=d.context_id, target=(3, 1), proposal=None
    )
    assert normal.command == row.command  # Future scarcity cannot affect adoption.
    next_cycle = ext.model_copy(
        update={"start_second": 60, "samples": (ext.samples[-1],) * len(ext.samples)}
    )
    second = c.advance(
        obs, context_id=d.context_id, target=(3, 1), proposal=None, external=next_cycle
    )
    assert second.before == row.after == second.simulation.device.samples[0].state
    assert c.deadline == 10
    evidence = UnifiedExecution(
        domain=d,
        initial=initial,
        status="passed",
        requested_steps=2,
        steps=tuple(c.steps),
        plans=tuple(c.plans),
        terminal_proof_digest=c.terminal_proof_digest,
        tracking_status="not_assessed",
    )
    verify_unified_execution(evidence)
    altered = row.first_forecast_excursion.model_copy(update={"second": 30})
    with pytest.raises(ValueError, match="does not recompute"):
        verify_unified_execution(evidence.model_copy(update={
            "steps": (row.model_copy(update={"first_forecast_excursion": altered}), second),
        }))


def test_cluster_failed_actual_network_is_saved_and_replayed():
    d = safety_domain(reserve=False)
    c = ClusterSafetyController(d)
    obs = observed(d)
    row = c.advance(obs, None, external=cluster_external(d, obs, load_factor=20))
    assert row.external_continuation == "unproven"
    assert c.minute == 1 and len(row.simulation[0].device.samples) == 61
    assert replay_cluster_safety(c.evidence()) == 1
    with pytest.raises(ValueError, match="external continuation"):
        c.advance(obs, None)


def test_reserve_uses_actual_endpoint_and_keeps_original_event_clock():
    d = safety_domain()
    c = ClusterSafetyController(d)
    event = c.accept_reserve_event()
    obs = observed(d)
    requests = tuple(r.required_reserve_mw * 0.1 for r in d.regions)
    row = c.advance(
        obs,
        None,
        reserve_requests=requests,
        external=cluster_external(d, obs, load_factor=1.00001),
    )
    assert row.actual_reserve_delivery and all(
        x.certified for x in row.actual_reserve_delivery
    )
    assert row.external_continuation == "certified", c.failure
    assert c.active_event == event and c.active_event.start_minute == 0
    assert replay_cluster_safety(c.evidence()) == 1


def test_cluster_resource_shortfall_can_rebuild_a_successor():
    d = safety_domain(reserve=False)
    regions = []
    for r in d.regions:
        p = list(r.initial.p_mw)
        i = next(i for i, x in enumerate(r.devices.resources) if x.kind == "wind")
        p[i] = 0.02
        regions.append(
            r.model_copy(
                update={"initial": r.initial.model_copy(update={"p_mw": tuple(p)})}
            )
        )
    d = d.model_copy(update={"regions": tuple(regions)})
    c = ClusterSafetyController(d)
    obs = observed(d)
    external = []
    for r, ext in zip(d.regions, cluster_external(d, obs), strict=True):
        i = next(i for i, x in enumerate(r.devices.resources) if x.kind == "wind")
        rows = []
        for k, s in enumerate(ext.samples):
            a = list(s.available_mw)
            if 20 <= k < 30:
                a[i] = 0
            rows.append(s.model_copy(update={"available_mw": tuple(a)}))
        external.append(ext.model_copy(update={"samples": tuple(rows)}))
    row = c.advance(obs, None, external=tuple(external))
    assert all(t.device.interventions for t in row.simulation)
    assert row.external_continuation == "certified", c.failure
    assert c.plan.start_minute == 1
    assert replay_cluster_safety(c.evidence()) == 1


def test_declared_event_does_not_change_another_regions_admission_boundary():
    domain = safety_domain(reserve=False)
    domain = domain.model_copy(update={"policy": domain.policy.model_copy(update={"replay_external_excursions": True})})
    measurements = list(observed(domain))
    second = measurements[1]
    measurements[1] = second.model_copy(update={"load_p_mw": (I(low=100, high=100),) * len(second.load_p_mw)})
    cycles = list(cluster_external(domain, tuple(measurements)))
    cycles[0] = cycles[0].model_copy(update={"event_ids": ("first-member-only",)})
    controller = ClusterSafetyController(domain)
    with pytest.raises(ValueError, match="declared load domain"):
        controller.advance(tuple(measurements), None, external=tuple(cycles))
    assert controller.minute == 0
