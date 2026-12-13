"""Check common-time PCC bounds through finite execution and saved replay."""

import pytest
from pydantic import ValidationError

from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective, UncertifiedIntervalPlan
from oilfield_energy.modules.dispatch.highs import select_exchange_options, select_loss_voltage_options
from oilfield_energy.modules.power_flow.contracts import (
    ACPathCertificate,
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
    PowerInterval,
)
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
    TubeResource,
    TubeStorage,
)
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    bind_cluster_domain,
    certify_cluster_finite_step,
    cluster_finite_continuation,
    prefer_loss_schedule,
    propose_exchange,
    replay_cluster_safety,
    retained_voltage_budget,
    run_device_feedback,
    verify_cluster_continuation,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterEnergyTarget,
    ClusterForecast,
    ClusterRegionDomain,
    ClusterSafetyDomain,
    ClusterSafetyEvidence,
    ClusterSafetyPolicy,
    ExecutionCheck,
    RegionalExecution,
)
from tests.support.ac_envelope import network


def _point(value: float) -> PowerInterval:
    return PowerInterval(low=value, high=value)


@pytest.mark.parametrize(("enable", "limit", "power", "minutes", "source"), [
    (False, 2.0, 0.4, 4, "backup"), (True, 2.0, 0.4, 4, "economic"), (True, 1.01, 0.4, 4, "backup"),
    (True, 1.1, -0.4, 4, "economic"),
    (True, 2.0, 0.4, 9, "economic"), (False, 2.0, 0.4, 9, "backup"), (True, 1.01, 0.4, 9, "backup"),
])
def test_storage_tail_requires_joint_capacity_and_terminal_inventory(enable, limit, power, minutes, source):
    base = _domain(affine=True).regions[0]
    storage = TubeStorage(
        resource_id="pcs", energy_mwh=PowerInterval(low=0.1, high=2), eta_charge=0.9, eta_discharge=0.95,
    )
    device = TubeResource(
        resource_id="pcs", bus="1", kind="storage", p=PowerInterval(low=-1, high=1),
        q=_point(0), s_mva=1, alpha_p=1, ramp_p_mw=1,
    )
    model = base.devices.model_copy(update={"resources": (device,), "storages": (storage,)})
    region = base.model_copy(update={
        "devices": model,
        "initial": MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={"pcs": 1}),
        "forecasts": (base.forecasts[0].model_copy(update={"available_mw": (0,)}),) * minutes,
        "required_receiving_branches": (0,),
    })
    policy = ClusterSafetyPolicy(
        terminal_boundary="study_end", finite_affine_ac=True, recover_storage_schedule=enable, maximum_return_minutes=4,
    )
    if not enable:
        assert "recover_storage_schedule" not in policy.model_dump()
    target = ClusterEnergyTarget(region=region.region, device_id="pcs", minute=minutes, low_mwh=0.999999, high_mwh=1.000001)
    domain = bind_cluster_domain(ClusterSafetyDomain(
        policy=policy, regions=(region,), import_limit_mw=limit, pf_target=0.9,
        context_id="pending", energy_targets=(target,),
    ))
    initial = (point_box(region.initial),)
    idle = (TubeCommand(p_mw=(0,), q_mvar=(0,)),)
    current = initial
    proofs = []
    for minute in range(minutes):
        proof = certify_cluster_finite_step(domain, current, idle, minute)
        proofs.append(proof)
        current = proof.endpoints
    plan = cluster_finite_continuation(domain, 0, initial, (idle,) * minutes, tuple(proofs))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    proposal = (TubeCommand(p_mw=(power,), q_mvar=(0,)),)
    opening = controller.advance((region.forecasts[0],), proposal, scale_rejected_economic=power < 0)
    assert opening.source == source
    if power < 0:
        assert power < opening.commands[0].p_mw[0] < 0
        assert "联合受电上限" in opening.reason
    assert verify_cluster_continuation(domain, controller.plan) == minutes
    if minutes > 4:
        assert controller.plan.steps[3].endpoints[0].p_mw == (_point(0),)
        assert controller.plan.commands[4:] == plan.commands[4:]
    for minute in range(1, minutes):
        row = controller.advance((region.forecasts[minute],), None)
        assert row.source == "backup"
    assert controller.states[0].storage_energy_mwh["pcs"] == pytest.approx(1, abs=1e-6)
    assert replay_cluster_safety(ClusterSafetyEvidence.model_validate_json(controller.evidence().model_dump_json())) == minutes


def _domain(*, affine: bool) -> ClusterSafetyDomain:
    q = PowerInterval(low=-0.7, high=0.7)
    model = MultiDeviceModel(
        resources=tuple(
            TubeResource(
                resource_id=key,
                bus="1",
                kind="svg",
                p=_point(0),
                q=q,
                s_mva=0.7,
                alpha_p=1,
                ramp_p_mw=0,
            )
            for key in ("svg-a", "svg-b")
        ),
        alpha_q=1,
        aggregate_q_ramp_mvar=2.5,
        step_minutes=1,
        storages=(),
        context_id="affine-device",
    )
    load = ClusterForecast(
        load_p_mw=(_point(0), _point(1)),
        load_q_mvar=(_point(0), _point(0.1)),
        available_mw=(0, 0),
    )
    return bind_cluster_domain(
        ClusterSafetyDomain(
            policy=ClusterSafetyPolicy(terminal_boundary="study_end", finite_affine_ac=affine),
            regions=tuple(
                ClusterRegionDomain(
                    region=name,
                    network=network().model_copy(update={"pf_min": 0.95}),
                    devices=model,
                    forecasts=(load,),
                    initial=MultiDeviceState(
                        p_mw=(0, 0), q_mvar=(0.6, -0.6), storage_energy_mwh={}
                    ),
                    required_reserve_mw=0,
                    recovery_deadline_minute=0,
                )
                for name in ("region-a", "region-b")
            ),
            import_limit_mw=3,
            pf_target=0.95,
            context_id="pending",
        )
    )


def test_startup_comparison_requires_same_domain_budget_and_lower_loss():
    domain = _domain(affine=True)
    initial = tuple(point_box(r.initial) for r in domain.regions)

    def schedule(q):
        commands = (TubeCommand(p_mw=(0, 0), q_mvar=(0.6, -0.6 + q)),) * 2
        proof = certify_cluster_finite_step(domain, initial, commands, 0)
        return cluster_finite_continuation(domain, 0, initial, (commands,), (proof,))

    kept = schedule(0)
    revised = schedule(0.1)
    assert prefer_loss_schedule(domain, kept, revised, 1.0) is revised
    assert prefer_loss_schedule(domain, revised, kept, 1.0) is revised
    assert prefer_loss_schedule(domain, kept, revised, 1e-12) is kept
    with pytest.raises(ValueError, match="same domain"):
        prefer_loss_schedule(domain, kept, revised.model_copy(update={"context_id": "other"}), 1.0)


def test_shared_time_backup_executes_and_replays_the_q_exchange():
    exchanged = (TubeCommand(p_mw=(0, 0), q_mvar=(-0.6, 0.6)),) * 2
    legacy = _domain(affine=False)
    assert "finite_affine_ac" not in legacy.policy.model_dump()
    with pytest.raises(PowerFactorEnvelopeFailure):
        certify_cluster_finite_step(
            legacy,
            tuple(point_box(r.initial) for r in legacy.regions),
            exchanged,
            0,
        )

    domain = _domain(affine=True)
    initial = tuple(point_box(r.initial) for r in domain.regions)
    step = certify_cluster_finite_step(domain, initial, exchanged, 0)
    assert step.pcc_q_mvar.high < 0.21
    legacy_payload = step.model_dump()
    del legacy_payload["networks"][0]["model"]
    assert type(step).model_validate(legacy_payload) == step
    plan = cluster_finite_continuation(domain, 0, initial, (exchanged,), (step,))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    assert verify_cluster_continuation(controller.domain, plan) == 1
    controller.advance(tuple(r.forecasts[0] for r in domain.regions), None)
    assert replay_cluster_safety(controller.evidence()) == 1


def test_shared_time_backup_still_rejects_an_actual_bad_power_factor():
    domain = _domain(affine=True)
    command = (TubeCommand(p_mw=(0, 0), q_mvar=(0.6, 0.6)),) * 2
    initial = tuple(point_box(r.initial) for r in domain.regions)
    with pytest.raises(PowerFactorEnvelopeFailure, match="affine interval AC unproven"):
        certify_cluster_finite_step(domain, initial, command, 0)


def _thermal_domain(depth: int, rating: float) -> ClusterSafetyDomain:
    base = _domain(affine=True)
    region = base.regions[0]
    wind, svg = region.devices.resources
    wind = wind.model_copy(update={
        "kind": "wind", "p": PowerInterval(low=0, high=0.6), "q": _point(0), "ramp_p_mw": 0.6,
    })
    net = region.network.model_copy(update={
        "branches": (region.network.branches[0].model_copy(update={"rating_mva": rating}),),
        "pf_min": 0.2,
    })
    forecast = ClusterForecast(
        load_p_mw=(_point(0), _point(0.8)), load_q_mvar=(_point(0), _point(0.8)),
        available_mw=(0.6, 0),
    )
    member = ClusterRegionDomain(
        region=region.region, network=net,
        devices=region.devices.model_copy(update={"resources": (wind, svg)}), forecasts=(forecast,),
        initial=MultiDeviceState(p_mw=(0.6, 0), q_mvar=(0, 0), storage_energy_mwh={}),
        required_reserve_mw=0, recovery_deadline_minute=0, required_receiving_branches=(0,),
    )
    return bind_cluster_domain(ClusterSafetyDomain(
        policy=ClusterSafetyPolicy(
            terminal_boundary="study_end", finite_affine_ac=True, finite_affine_ac_bisections=depth,
        ),
        regions=(member,), import_limit_mw=1, pf_target=0.2, context_id="pending",
    ))


def test_finite_thermal_path_keeps_segment_evidence_through_saved_replay():
    command = (TubeCommand(p_mw=(0, 0), q_mvar=(0, 0.6)),)
    legacy = _thermal_domain(0, 0.95)
    domain = _thermal_domain(3, 0.95)
    initial = (point_box(domain.regions[0].initial),)
    assert "finite_affine_ac_bisections" not in legacy.policy.model_dump()
    assert domain.context_id != legacy.context_id
    with pytest.raises(NetworkEnvelopeFailure, match="branch envelope"):
        certify_cluster_finite_step(legacy, initial, command, 0)

    proof = certify_cluster_finite_step(domain, initial, command, 0)
    certificate, = proof.networks
    assert isinstance(certificate, ACPathCertificate)
    assert certificate.segments[0].start_fraction == 0
    assert certificate.segments[-1].end_fraction == 1
    assert certificate.branch_mva_upper[0] <= 0.95
    assert proof.receiving_lower_mw_by_region["region-a"][0] == pytest.approx(0.2)

    plan = cluster_finite_continuation(domain, 0, initial, (command,), (proof,))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    controller.advance((domain.regions[0].forecasts[0],), None)
    archive = ClusterSafetyEvidence.model_validate_json(controller.evidence().model_dump_json())
    assert archive.steps[0].path.networks == (certificate,)
    assert verify_cluster_continuation(domain, archive.initial_continuation) == 1
    assert replay_cluster_safety(archive) == 1


def test_finite_subdivision_rejects_an_unsafe_endpoint():
    domain = _thermal_domain(3, 0.81)
    initial = (point_box(domain.regions[0].initial),)
    command = (TubeCommand(p_mw=(0, 0), q_mvar=(0, 0.6)),)
    with pytest.raises(NetworkEnvelopeFailure, match="branch envelope"):
        certify_cluster_finite_step(domain, initial, command, 0)


def test_bisection_requires_the_finite_affine_policy():
    with pytest.raises(ValidationError, match="requires finite affine AC verification"):
        ClusterSafetyPolicy(finite_affine_ac_bisections=1)


def _exchange_controller():
    source = _domain(affine=True)
    regions = tuple(r.model_copy(update={"forecasts": r.forecasts * 3}) for r in source.regions)
    domain = bind_cluster_domain(source.model_copy(update={"regions": regions}))
    initial = tuple(point_box(r.initial) for r in regions)
    retained = (TubeCommand(p_mw=(0, 0), q_mvar=(0.6, -0.6)),) * 2
    proofs = []
    current = initial
    for minute in range(3):
        proof = certify_cluster_finite_step(domain, current, retained, minute)
        proofs.append(proof)
        current = proof.endpoints
    plan = cluster_finite_continuation(domain, 0, initial, (retained,) * 3, tuple(proofs))
    return ClusterSafetyController(domain, build_finite_backup=lambda _: plan), tuple(
        region.forecasts[0] for region in regions
    )


@pytest.mark.parametrize("q", [-0.08, 0.08])
def test_incremental_exchange_recovers_and_expires(q):
    controller, observed = _exchange_controller()
    initial = controller.states
    offer = propose_exchange(controller, observed, (0., q), select_exchange_options, maximum_shortfall=(.01, .01))
    assert offer.commands is not None and offer.predicted[1] == pytest.approx(q, abs=.01)
    assert controller.minute == 0 and controller.states == initial
    assert offer.recovery_at(controller) is None
    assert controller.advance(observed, offer.commands).commands == offer.commands
    recovery = offer.recovery_at(controller)
    assert recovery is not None
    assert controller.advance(observed, recovery).after == initial
    assert offer.recovery_at(controller) is None
    assert replay_cluster_safety(controller.evidence()) == 2
    with pytest.raises(ValueError, match="two available"):
        propose_exchange(controller, observed, (0., q), select_exchange_options, maximum_shortfall=None)


def test_exchange_requires_axis_tolerance_and_declines_unavailable_active_power():
    controller, observed = _exchange_controller()
    offer = propose_exchange(controller, observed, (5., .08), select_exchange_options, maximum_shortfall=(.01, .01))
    assert offer.commands is None and offer.recovery is None and offer.rejected
    assert controller.advance(observed, offer.commands).source == "backup"
    assert offer.recovery_at(controller) is None
    assert replay_cluster_safety(controller.evidence()) == 1


def test_exchange_rejects_invalid_selector_and_unavailable_measurement():
    controller, observed = _exchange_controller()
    with pytest.raises(ValueError, match="invalid exchange options"):
        propose_exchange(controller, observed, (0., .08), lambda *_: (0, -1), maximum_shortfall=None)
    with pytest.raises(ValueError, match="region axis"):
        propose_exchange(controller, observed[:-1], (0., .08), select_exchange_options, maximum_shortfall=None)
    assert controller.minute == 0


def test_cost_recovery_retains_reactive_changes_per_region_under_joint_proof():
    domain = _domain(affine=True)
    initial = tuple(point_box(region.initial) for region in domain.regions)
    retained = (TubeCommand(p_mw=(0, 0), q_mvar=(0.6, -0.6)),) * 2
    proof = certify_cluster_finite_step(domain, initial, retained, 0)
    plan = cluster_finite_continuation(domain, 0, initial, (retained,), (proof,))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    first = TubeCommand(p_mw=(0, 0), q_mvar=(0.6, 0.6))
    second = TubeCommand(p_mw=(0, 0), q_mvar=(-0.6, 0.6))
    row = controller.advance(
        tuple(region.forecasts[0] for region in domain.regions),
        (first, second),
        scale_rejected_economic="regional_cost",
    )
    assert row.source == "economic"
    assert row.commands[0] != first
    assert row.commands[1] == second
    assert all(command.p_mw == (0, 0) for command in row.commands)
    assert replay_cluster_safety(controller.evidence()) == 1


@pytest.mark.parametrize(("reactive", "voltage_budget", "expected"), (
    (-0.1, None, "网损"),
    (0.1, 1e-8, "电压偏差"),
    (0.1, 0.1, ""),
))
def test_jointly_safe_loss_proposal_must_improve_the_recovery_objective(reactive, voltage_budget, expected):
    domain = _domain(affine=True)
    initial = tuple(point_box(region.initial) for region in domain.regions)
    retained = (TubeCommand(p_mw=(0, 0), q_mvar=(0.6, -0.6)),) * len(domain.regions)
    candidate = (TubeCommand(p_mw=(0, 0), q_mvar=(0, reactive)),) * len(domain.regions)
    proof = certify_cluster_finite_step(domain, initial, retained, 0)
    plan = cluster_finite_continuation(domain, 0, initial, (retained,), (proof,))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    assert controller.certify_candidate(candidate).commands[0] == candidate

    row = controller.advance(
        tuple(region.forecasts[0] for region in domain.regions), candidate,
        scale_rejected_economic=ClusterIntervalObjective("loss", voltage_budget),
        allow_loss_recovery=False,
    )

    if expected:
        assert row.source == "backup"
        assert row.commands == retained
        assert expected in row.reason
    else:
        assert row.source == "economic"
        assert row.commands == candidate
    assert replay_cluster_safety(controller.evidence()) == 1


@pytest.mark.parametrize("voltage_budget", (None, 0.00000001))
def test_loss_recovery_selects_compensation_with_a_strict_voltage_budget(voltage_budget):
    domain = _domain(affine=True)
    initial = tuple(point_box(region.initial) for region in domain.regions)
    held = TubeCommand(p_mw=(0, 0), q_mvar=(0.6, -0.6))
    retained = (held,) * len(domain.regions)
    proof = certify_cluster_finite_step(domain, initial, retained, 0)
    plan = cluster_finite_continuation(domain, 0, initial, (retained,), (proof,))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    capacitive = TubeCommand(p_mw=(0, 0), q_mvar=(0.6, 0.6))
    inductive = TubeCommand(p_mw=(0, 0), q_mvar=(-0.6, -0.6))

    row = controller.advance(
        tuple(region.forecasts[0] for region in domain.regions),
        (capacitive, inductive),
        scale_rejected_economic=ClusterIntervalObjective("loss", voltage_budget),
    )

    if voltage_budget is None:
        assert row.source == "economic"
        assert sum(row.commands[0].q_mvar) == pytest.approx(0.15)
        assert row.commands[0].p_mw == held.p_mw
        assert row.commands[1] == held
    else:
        assert row.source == "backup"
        assert row.commands == retained
    assert replay_cluster_safety(controller.evidence()) == 1


@pytest.mark.parametrize(("objective", "expected"), (
    (ClusterIntervalObjective("loss", 0.1), "economic"),
    (ClusterIntervalObjective("loss", 1e-8), "backup"),
    (ClusterIntervalObjective("cost"), "backup"),
))
def test_missing_rolling_dispatch_uses_only_certified_svg_recovery(objective, expected):
    base = _domain(affine=True)
    regions = tuple(region.model_copy(update={"forecasts": region.forecasts * 2}) for region in base.regions)
    domain = bind_cluster_domain(base.model_copy(update={"regions": regions}))
    initial = tuple(point_box(region.initial) for region in regions)
    retained = tuple(TubeCommand(p_mw=region.initial.p_mw, q_mvar=region.initial.q_mvar) for region in regions)
    first = certify_cluster_finite_step(domain, initial, retained, 0)
    second = certify_cluster_finite_step(domain, first.endpoints, retained, 1)
    plan = cluster_finite_continuation(domain, 0, initial, (retained, retained), (first, second))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)

    def missing_dispatch(*_):
        raise UncertifiedIntervalPlan("no dispatch before the rolling deadline")

    result = run_device_feedback(
        controller.domain, update_minutes=2, propose=missing_dispatch,
        observe=lambda minute: tuple(region.forecasts[minute] for region in regions),
        controller=controller, scale_rejected_economic=objective, select_loss_options=select_loss_voltage_options,
    )
    assert not result.safety.failure
    opening, tail = result.safety.steps
    assert opening.source == expected
    assert tuple(command.p_mw for command in opening.commands) == tuple(command.p_mw for command in retained)
    if expected == "economic":
        assert opening.commands != retained
        assert "本地 SVG" in opening.reason
    else:
        assert opening.commands == retained
    assert tail.source == "backup"
    assert tail.commands == retained
    assert tail.after == tuple(region.initial for region in regions)
    assert replay_cluster_safety(result.safety) == 2


@pytest.mark.parametrize("unavailable", ["raises", "unbounded", "wrong_mode"])
def test_voltage_budget_is_refreshed_per_window_and_failure_keeps_backup(unavailable):
    base = _domain(affine=True)
    regions = tuple(region.model_copy(update={"forecasts": region.forecasts * 4}) for region in base.regions)
    domain = bind_cluster_domain(base.model_copy(update={"regions": regions}))
    initial = tuple(point_box(region.initial) for region in regions)
    retained = tuple(TubeCommand(p_mw=r.initial.p_mw, q_mvar=r.initial.q_mvar) for r in regions)
    box = initial
    proofs = []
    for minute in range(4):
        proof = certify_cluster_finite_step(domain, box, retained, minute)
        proofs.append(proof)
        box = proof.endpoints
    plan = cluster_finite_continuation(domain, 0, initial, (retained,)*4, tuple(proofs))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    calls = []

    def observe(t):
        return tuple(r.forecasts[t] for r in regions)

    def objective(t):
        calls.append(("budget", t))
        ceiling = retained_voltage_budget(controller.domain, controller.states, observe(t), t, controller.plan)
        assert ceiling > 0
        if t:
            if unavailable == "raises":
                raise ValueError("missing voltage reference")
            return ClusterIntervalObjective("loss" if unavailable == "unbounded" else "cost")
        return ClusterIntervalObjective("loss", ceiling)

    def missing(t, _):
        calls.append(("plan", t))
        raise UncertifiedIntervalPlan("late plan")

    with pytest.raises(ValueError, match="schedule"):
        retained_voltage_budget(domain, controller.states, observe(0), -1, plan)
    with pytest.raises(ValueError, match="schedule"):
        retained_voltage_budget(domain, controller.states, observe(0), 0,
                                plan.model_copy(update={"valid_until_minute": None}))
    result = run_device_feedback(
        controller.domain, update_minutes=2, propose=missing, observe=observe, controller=controller,
        scale_rejected_economic=objective, select_loss_options=select_loss_voltage_options,
    )
    assert calls == [("budget", 0), ("plan", 0), ("budget", 2)]
    assert [step.source for step in result.safety.steps[2:]] == ["backup", "backup"]
    assert replay_cluster_safety(result.safety) == 4


@pytest.mark.parametrize(("allow", "expected"), ((True, "economic"), (False, "backup")))
def test_rejected_flat_offer_preserves_independent_local_svg_option(allow, expected):
    domain = _domain(affine=True)
    initial = tuple(point_box(region.initial) for region in domain.regions)
    retained = tuple(TubeCommand(p_mw=r.initial.p_mw, q_mvar=r.initial.q_mvar) for r in domain.regions)
    proof = certify_cluster_finite_step(domain, initial, retained, 0)
    plan = cluster_finite_continuation(domain, 0, initial, (retained,), (proof,))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    row = controller.advance(
        tuple(region.forecasts[0] for region in domain.regions), retained,
        scale_rejected_economic=ClusterIntervalObjective("loss", 0.1),
        select_loss_options=select_loss_voltage_options, allow_loss_recovery=allow,
    )
    assert row.source == expected
    assert tuple(c.p_mw for c in row.commands) == tuple(c.p_mw for c in retained)
    assert (row.commands != retained) == allow
    assert replay_cluster_safety(controller.evidence()) == 1


@pytest.mark.parametrize(("recovery_minutes", "source"), ((2, "economic"), (4, "backup")))
def test_loss_recovery_scores_the_retained_commands_through_the_forecast_tail(recovery_minutes, source):
    base = _domain(affine=True).regions[0]
    device = base.devices.model_copy(update={"resources": base.devices.resources[:1], "alpha_q": 0.3})
    region = ClusterRegionDomain(
        region=base.region, network=base.network.model_copy(update={"pf_min": 0.8}), devices=device,
        forecasts=tuple(ClusterForecast(
            load_p_mw=(_point(0), _point(1)), load_q_mvar=(_point(0), _point(reactive)), available_mw=(0,),
        ) for reactive in (0.3, 0.1, -0.45, -0.45)),
        initial=MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={}),
        required_reserve_mw=0, recovery_deadline_minute=0,
    )
    policy = ClusterSafetyPolicy(
        terminal_boundary="study_end", finite_affine_ac=True, loss_recovery_minutes=recovery_minutes,
    )
    domain = bind_cluster_domain(ClusterSafetyDomain(
        policy=policy, regions=(region,), import_limit_mw=2, pf_target=0.8, context_id="pending",
    ))
    initial = (point_box(region.initial),)
    retained = (TubeCommand(p_mw=(0,), q_mvar=(0,)),)
    proofs = []
    current = initial
    for minute, _ in enumerate(region.forecasts):
        proof = certify_cluster_finite_step(domain, current, retained, minute)
        proofs.append(proof)
        current = proof.endpoints
    plan = cluster_finite_continuation(domain, 0, initial, (retained,) * len(proofs), tuple(proofs))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)

    oversized_request = (TubeCommand(p_mw=(0,), q_mvar=(1.4,)),)
    row = controller.advance(
        (region.forecasts[0],), oversized_request, scale_rejected_economic=ClusterIntervalObjective("loss"),
    )

    assert row.source == source
    if source == "economic":
        assert 0 < row.commands[0].q_mvar[0] <= 0.7
        assert "loss_recovery_minutes" not in domain.policy.model_dump()
    else:
        assert row.commands == retained
        assert domain.policy.model_dump()["loss_recovery_minutes"] == 4
    assert replay_cluster_safety(ClusterSafetyEvidence.model_validate_json(controller.evidence().model_dump_json())) == 1


@pytest.mark.parametrize("loss_budget", (None, 1e-8))
def test_dispatch_reprojects_the_window_after_an_unchanged_backup_was_used(loss_budget):
    base = _domain(affine=True)
    domain = bind_cluster_domain(base.model_copy(update={
        "regions": tuple(region.model_copy(update={"forecasts": region.forecasts * 2}) for region in base.regions),
    }))
    initial = tuple(point_box(region.initial) for region in domain.regions)
    held = TubeCommand(p_mw=(0, 0), q_mvar=(0.6, -0.6))
    commands = (held,) * len(domain.regions)
    first = certify_cluster_finite_step(domain, initial, commands, 0)
    second = certify_cluster_finite_step(domain, first.endpoints, commands, 1)
    fallback = cluster_finite_continuation(domain, 0, initial, (commands, commands), (first, second))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: fallback)
    unsafe = TubeCommand(p_mw=(0, 0), q_mvar=(0.6, 0.6))
    aim = TubeCommand(p_mw=(0, 0), q_mvar=(-0.6, 0.6))
    plan = tuple(RegionalExecution(
        region=region.region,
        status="passed",
        time_minutes=(0,),
        p_mw=(1,), q_mvar=(0.1,), p_target_mw=(1,), q_target_mvar=(0.1,), storage_power_mw=(0,),
        checks=(ExecutionCheck(code="AC_NETWORK", label="planned interval AC", status="passed"),),
        nominal_commands=(unsafe, held),
        resource_p_mw={device.resource_id: (power,) for device, power in zip(region.devices.resources, aim.p_mw, strict=True)},
        resource_q_mvar={device.resource_id: (power,) for device, power in zip(region.devices.resources, aim.q_mvar, strict=True)},
    ) for region in domain.regions)
    expected = controller.commands_for_endpoints((aim,) * len(domain.regions))
    assert expected != commands
    result = run_device_feedback(
        controller.domain, update_minutes=2, propose=lambda *_: plan,
        observe=lambda minute: tuple(r.forecasts[minute] for r in domain.regions),
        controller=controller,
        scale_rejected_economic=ClusterIntervalObjective("loss", loss_budget) if loss_budget else False,
    )
    assert not result.safety.failure
    assert result.safety.steps[0].source == "backup"
    second_step = result.safety.steps[1]
    if loss_budget is None:
        assert second_step.source == "economic"
        assert second_step.commands == expected
    else:
        assert second_step.source == "backup"
        assert second_step.commands == commands
        assert "电压偏差" in second_step.reason
    assert replay_cluster_safety(result.safety) == 2


@pytest.mark.parametrize("next_load", (0.25, 0.75))
def test_cluster_receiving_scope_checks_the_successor_load_despite_positive_pcc(next_load):
    base = _domain(affine=True)
    local, other = base.regions
    pv = TubeResource(
        resource_id="pv", bus="1", kind="pv", p=PowerInterval(low=0, high=0.6),
        q=_point(0), s_mva=1, alpha_p=1, ramp_p_mw=1,
    )
    first = local.forecasts[0].model_copy(update={"available_mw": (0, 0, 0.6)})
    following = first.model_copy(update={"load_p_mw": (_point(0.8), _point(next_load))})
    local = local.model_copy(update={
        "devices": local.devices.model_copy(update={"resources": (*local.devices.resources, pv)}),
        "initial": MultiDeviceState(p_mw=(0, 0, 0.55), q_mvar=(0, 0, 0), storage_energy_mwh={}),
        "forecasts": (first, following),
        "required_receiving_branches": (0,),
    })
    domain = bind_cluster_domain(base.model_copy(update={
        "regions": (local, other.model_copy(update={"forecasts": other.forecasts * 2})),
    }))
    initial = tuple(point_box(r.initial) for r in domain.regions)
    commands = (
        TubeCommand(p_mw=(0, 0, 0.55), q_mvar=(0, 0, 0)),
        TubeCommand(p_mw=(0, 0), q_mvar=(0.6, -0.6)),
    )
    if next_load < 0.55:
        unrestricted = bind_cluster_domain(domain.model_copy(update={
            "regions": (local.model_copy(update={"required_receiving_branches": ()}), domain.regions[1]),
        }))
        assert certify_cluster_finite_step(unrestricted, initial, commands, 1).pcc_p_mw.low > 0
        with pytest.raises(ValueError, match="branch 0 receiving power unproven"):
            certify_cluster_finite_step(domain, initial, commands, 0)
    else:
        proof = certify_cluster_finite_step(domain, initial, commands, 0)
        assert 0.19 < proof.receiving_lower_mw_by_region[local.region][0] < 0.21
        following_proof = certify_cluster_finite_step(domain, proof.endpoints, commands, 1)
        missing = proof.model_copy(update={"receiving_lower_mw_by_region": {}})
        incomplete = cluster_finite_continuation(domain, 0, initial, (commands, commands), (missing, following_proof))
        with pytest.raises(ValueError, match="lacks its declared regional receiving evidence"):
            ClusterSafetyController(domain, build_finite_backup=lambda _: incomplete)


def test_partial_network_reuse_still_checks_combined_pcc_and_directed_endpoints(monkeypatch):
    from oilfield_energy.workflows.cluster_execution import safety_network
    from oilfield_energy.workflows.cluster_execution.api import NetworkCertificateCache

    base = _domain(affine=True)
    regions = tuple(
        r.model_copy(update={"required_receiving_branches": (0,), "forecasts": r.forecasts * 2,
                             "initial": r.initial.model_copy(update={"q_mvar": (0, 0)})})
        for r in base.regions
    )
    domain = bind_cluster_domain(base.model_copy(update={"regions": regions}))
    boxes = tuple(point_box(r.initial) for r in regions)
    idle = TubeCommand(p_mw=(0, 0), q_mvar=(0, 0))
    assist = idle.model_copy(update={"q_mvar": (0.05, 0)})
    cache = NetworkCertificateCache(domain)
    calls = []
    checks = []
    joint = []
    old_region = safety_network._certify_region_box
    old_direction = safety_network.certify_regional_receiving
    old_pcc = safety_network.certify_joint_pcc

    def region(r, box, forecast, minute):
        calls.append((r.region, minute))
        return old_region(r, box, forecast, minute)

    def direction(r, transition, minute, certificate):
        checks.append((r.region, minute))
        return old_direction(r, transition, minute, certificate)

    def combined(*args, **kwargs):
        joint.append(True)
        return old_pcc(*args, **kwargs)

    monkeypatch.setattr(safety_network, "_certify_region_box", region)
    monkeypatch.setattr(safety_network, "certify_regional_receiving", direction)
    monkeypatch.setattr(safety_network, "certify_joint_pcc", combined)
    a = certify_cluster_finite_step(domain, boxes, (idle, idle), 0, network_verifier=cache)
    a.receiving_lower_mw_by_region[regions[1].region][0] = -1
    b = certify_cluster_finite_step(domain, boxes, (assist, idle), 0, network_verifier=cache)
    assert calls == checks == [(regions[0].region, 0), (regions[1].region, 0), (regions[0].region, 0)]
    assert len(joint) == 2
    assert b.receiving_lower_mw_by_region[regions[1].region][0] > 0
    # The same path hull traversed backwards has a different load-jump endpoint.
    c = certify_cluster_finite_step(domain, b.endpoints, (idle, idle), 0, network_verifier=cache)
    assert c.paths == b.paths
    assert len(calls) == 3 and len(checks) == 4
    d = certify_cluster_finite_step(domain, boxes, (assist, idle), 1, network_verifier=cache)
    assert len(calls) == 5 and len(checks) == 6
    assert b == certify_cluster_finite_step(domain, boxes, (assist, idle), 0)
    assert c == certify_cluster_finite_step(domain, b.endpoints, (idle, idle), 0)
    assert d == certify_cluster_finite_step(domain, boxes, (assist, idle), 1)


@pytest.mark.parametrize(("mode", "reactive", "active", "source"), (
    ("loss", 0.0, -0.05, "backup"),
    ("loss", 0.1, -0.05, "economic"),
    ("loss", -0.1, -0.05, "backup"),
    ("economic", 0.0, 0.3, "economic"),
))
def test_local_loss_scoring_cannot_spend_unscheduled_inventory(mode, reactive, active, source):
    base = _domain(affine=True)
    storage = TubeStorage(
        resource_id="pcs", energy_mwh=PowerInterval(low=0.1, high=2), eta_charge=0.9, eta_discharge=0.95,
    )
    pcs = TubeResource(
        resource_id="pcs", bus="1", kind="storage", p=PowerInterval(low=-1, high=1),
        q=_point(0), s_mva=1, alpha_p=1, ramp_p_mw=1,
    )
    model = base.regions[0].devices
    devices = model.model_copy(update={"resources": (pcs, model.resources[1]), "storages": (storage,)})
    state = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    regions = tuple(r.model_copy(update={"devices": devices, "initial": state}) for r in base.regions)
    domain = bind_cluster_domain(base.model_copy(update={"regions": regions}))
    initial = tuple(point_box(region.initial) for region in regions)
    retained = (TubeCommand(p_mw=(-0.05, 0), q_mvar=(0, 0)),) * len(regions)
    candidate = (TubeCommand(p_mw=(0.3, 0), q_mvar=(0, reactive)),) * len(regions)
    proof = certify_cluster_finite_step(domain, initial, retained, 0)
    plan = cluster_finite_continuation(domain, 0, initial, (retained,), (proof,))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    assert controller.certify_candidate(candidate).commands[0] == candidate
    recorded = controller.advance(
        tuple(r.forecasts[0] for r in regions), candidate,
        scale_rejected_economic=ClusterIntervalObjective("loss", 0.1) if mode == "loss" else False,
        allow_loss_recovery=False,
    )
    assert recorded.source == source
    for command, after in zip(recorded.commands, recorded.after, strict=True):
        assert command.p_mw == (active, 0)
        assert command.q_mvar == (0, reactive if source == "economic" else 0)
        assert (after.storage_energy_mwh["pcs"] > 1) == (mode == "loss")
    assert replay_cluster_safety(controller.evidence()) == 1


@pytest.mark.parametrize("kind", ("wind", "pv"))
@pytest.mark.parametrize(("offer", "expected"), ((0.1, 0.3), (0.4, 0.4)))
def test_local_loss_scoring_preserves_renewable_dispatch_and_admits_increases(kind, offer, expected):
    base = _domain(affine=True)
    local = base.regions[0]
    gen = TubeResource(
        resource_id="generator", bus="1", kind=kind, p=PowerInterval(low=0, high=0.6),
        q=_point(0), s_mva=1, alpha_p=1, ramp_p_mw=1,
    )
    model = local.devices.model_copy(update={"resources": (gen, local.devices.resources[1])})
    forecast = local.forecasts[0].model_copy(update={"available_mw": (0.6, 0)})
    region = local.model_copy(update={
        "devices": model,
        "initial": MultiDeviceState(p_mw=(0.3, 0), q_mvar=(0, 0), storage_energy_mwh={}),
        "forecasts": (forecast,),
    })
    domain = bind_cluster_domain(base.model_copy(update={"regions": (region,)}))
    initial = (point_box(region.initial),)
    retained = (TubeCommand(p_mw=(0.3, 0), q_mvar=(0, 0)),)
    proof = certify_cluster_finite_step(domain, initial, retained, 0)
    plan = cluster_finite_continuation(domain, 0, initial, (retained,), (proof,))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    row = controller.advance(
        (forecast,), (TubeCommand(p_mw=(offer, 0), q_mvar=(0, 0.1)),),
        scale_rejected_economic=ClusterIntervalObjective("loss", 0.1),
    )
    assert row.source == "economic"
    assert row.commands == (TubeCommand(p_mw=(expected, 0), q_mvar=(0, 0.1)),)
    assert replay_cluster_safety(controller.evidence()) == 1


def _parent_domain(next_load=0.25, *, group=False):
    base = _domain(affine=True)
    local = base.regions[0]
    pv = TubeResource(
        resource_id="pv", bus="1", kind="pv", p=PowerInterval(low=0, high=0.6),
        q=_point(0), s_mva=1, alpha_p=1, ramp_p_mw=1,
    )
    first = local.forecasts[0].model_copy(update={
        "load_p_mw": (_point(1), _point(0.25)), "available_mw": (0, 0, 0.6),
    })
    following = first.model_copy(update={"load_p_mw": (_point(1), _point(next_load))})
    local = local.model_copy(update={
        "devices": local.devices.model_copy(update={"resources": (*local.devices.resources, pv)}),
        "initial": MultiDeviceState(p_mw=(0, 0, 0.55), q_mvar=(0, 0, 0), storage_energy_mwh={}),
        "forecasts": (first, following),
        "required_parent_receiving_branches": (0,),
    })
    domain = bind_cluster_domain(base.model_copy(update={
        "policy": base.policy.model_copy(update={"group_native_ac": group}),
        "regions": (local,),
    }))
    return domain, (point_box(local.initial),), (TubeCommand(p_mw=(0, 0, 0.55), q_mvar=(0, 0, 0)),)


def test_parent_station_requires_actual_import_including_own_loss_and_successor_load():
    domain, initial, commands = _parent_domain(0.65)
    with pytest.raises(NetworkEnvelopeFailure, match="parent terminal"):
        certify_cluster_finite_step(domain, initial, commands, 0)
    domain, initial, commands = _parent_domain(0.55)
    # Zero net active demand at the child, but reactive current still consumes active line loss.
    with pytest.raises(NetworkEnvelopeFailure, match="parent terminal"):
        certify_cluster_finite_step(domain, initial, commands, 0)
    region = domain.regions[0]
    with pytest.raises(ValidationError, match="distinct"):
        ClusterRegionDomain.model_validate({**region.model_dump(), "required_receiving_branches": (0,)})
    with pytest.raises(ValidationError, match="distinct"):
        ClusterRegionDomain.model_validate({**region.model_dump(), "required_parent_receiving_branches": (1,)})


@pytest.mark.parametrize("group", (True, False))
@pytest.mark.parametrize("event", ("none", "interior", "opening", "closing"))
def test_parent_meter_native_applies_to_both_switch_states_and_detailed_fallback(group, event):
    from oilfield_energy.modules.studies.contracts import ExternalCycle, ExternalLoad, ExternalSample, SecondInputPolicy

    domain, initial, commands = _parent_domain(group=group)
    r = domain.regions[0]
    forecast = r.forecasts[0]
    first = certify_cluster_finite_step(domain, initial, commands, 0)
    assert 0.29 < first.receiving_lower_mw_by_region[r.region][0] < 0.3
    second = certify_cluster_finite_step(domain, first.endpoints, commands, 1)
    plan = cluster_finite_continuation(domain, 0, initial, (commands, commands), (first, second))
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)
    nominal = ExternalSample(
        load_p_mw=(1, 0.25), load_q_mvar=(0, 0.1), available_mw=forecast.available_mw,
    )
    high = nominal.model_copy(update={"load_p_mw": (1, 0.65)})
    samples = [nominal] * 61
    if event == "interior":
        samples[20] = high
    if event == "opening":
        samples[60] = high
    closing = high if event == "closing" else nominal
    cycle = ExternalCycle(
        start_second=0, bus_ids=r.network.buses,
        resource_ids=tuple(d.resource_id for d in r.devices.resources),
        policy=SecondInputPolicy(), source="native_recipe", source_sha256="a" * 64,
        samples=tuple(samples), closing_load=ExternalLoad(load_p_mw=closing.load_p_mw, load_q_mvar=closing.load_q_mvar),
    )
    trace, = controller._simulate(commands, (forecast,), (cycle,))
    assert trace.parent_receiving_branches == (0,)
    if event == "none":
        assert not trace.failure
        assert 0.29 < trace.feeder_receiving_lower_mw[0] < 0.3
        row = controller.advance((forecast,), None, external=(cycle,))
        assert row.external_continuation == "certified"
        assert replay_cluster_safety(ClusterSafetyEvidence.model_validate_json(
            controller.evidence().model_dump_json()
        )) == 1
    else:
        assert "receiving direction" in trace.failure
        assert trace.feeder_receiving_lower_mw[0] < 0


def test_parent_import_screen_covers_only_requested_minutes_and_rejects_strict_deficit():
    from math import nextafter

    from oilfield_energy.workflows.cluster_execution.api import require_parent_import_capacity

    equal, _, _ = _parent_domain(0.6)
    require_parent_import_capacity(equal.regions[0], 0, 2)
    over, _, _ = _parent_domain(nextafter(0.6, 1))
    r = over.regions[0]
    require_parent_import_capacity(r, 0, 1)
    with pytest.raises(UncertifiedIntervalPlan, match="第 1 分钟") as error:
        require_parent_import_capacity(r, 0, 2)
    assert not error.value.ac_assessed and not error.value.budget_exhausted
    with pytest.raises(ValueError, match="window"):
        require_parent_import_capacity(r, 0, 3)
    require_parent_import_capacity(r.model_copy(update={"required_parent_receiving_branches": ()}), 0, 2)


def test_parent_import_backup_requires_matching_terminal_identity():
    domain, initial, commands = _parent_domain()
    first = certify_cluster_finite_step(domain, initial, commands, 0)
    second = certify_cluster_finite_step(domain, first.endpoints, commands, 1)
    bad = first.model_copy(update={"parent_receiving_branches_by_region": {}})
    plan = cluster_finite_continuation(domain, 0, initial, (commands, commands), (bad, second))
    with pytest.raises(ValueError, match="lacks its declared regional"):
        ClusterSafetyController(domain, build_finite_backup=lambda _: plan)


def test_station_mapping_binds_the_metered_bus_and_preserves_parallel_shares():
    from oilfield_energy.modules.power_flow.api import DailyPowerFactorLine, station_import_branches

    grid = network()
    meter = DailyPowerFactorLine(branch_id="line", label="meter", station_bus="0")
    assert station_import_branches(grid, ("line",), (meter,)) == ((), (0,))
    circuits = tuple(DailyPowerFactorLine.model_validate({
        "branch_id": key, "label": key, "station_bus": "1",
        "parallel_meter": {"equivalent_branch_id": "line", "power_fraction": fraction},
    }) for key, fraction in (("first", 0.25), ("second", 0.75)))
    assert station_import_branches(grid, ("line",), circuits) == ((0,), ())
    with pytest.raises(ValueError, match="conflicting"):
        station_import_branches(grid, ("line",), (meter, *circuits))
    with pytest.raises(ValueError, match="outside active"):
        station_import_branches(grid, ("open",), (meter,))
    with pytest.raises(ValueError, match="not a terminal"):
        station_import_branches(grid, ("line",), (meter.model_copy(update={"station_bus": "wrong"}),))
    with pytest.raises(ValueError, match="duplicate"):
        station_import_branches(grid, ("line",), (meter, meter))
