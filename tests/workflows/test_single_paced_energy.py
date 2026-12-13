"""Finite backup construction and selection preserve the original energy deadlines."""

from dataclasses import replace

import pytest

from oilfield_energy.modules.control.api import held_energy_return_commands
from oilfield_energy.modules.dispatch.contracts import LinearDispatchInput, StorageEnergyCheckpoint
from oilfield_energy.modules.dispatch.highs import solve_feeder_active_plan, solve_linear_dispatch
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    point_box,
    propagate_device_command,
)
from oilfield_energy.modules.resources.contracts import (
    InitialSources,
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
    TubeResource,
    TubeStorage,
)
from oilfield_energy.modules.studies.contracts import (
    ExternalCycle,
    ExternalSample,
    SecondInputPolicy,
)
from oilfield_energy.workflows.single_execution.allocation import allocation_options, renewable_regulators
from oilfield_energy.workflows.single_execution.api import (
    StartupInputs,
    UnifiedSingleController,
    audit_finite_forecast,
    build_linear_finite_backup,
    certify_unified_plan,
    device_model_at,
    initialize_fleets,
    prefer_economic_finite_backup,
    unified_network_box,
)
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    FiniteBackup,
    FirmGeneration,
    SingleForecastEnvelope,
    SingleResearchPolicy,
    TerminalEnergyTask,
    UnifiedDomain,
)
from oilfield_energy.workflows.single_execution.feeder_backup_refinement import (
    _RedispatchCandidate,
    _select_disjoint_windows,
)
from oilfield_energy.workflows.single_execution.feeder_storage_backup import (
    prefer_feeder_active_backup,
)
from oilfield_energy.workflows.single_execution.tracking import _certify_strategy
from tests.support.ac_envelope import network


def _domain(*, pace: bool) -> UnifiedDomain:
    zero = PowerInterval(low=0, high=0)
    limits = PowerInterval(low=0.999999, high=1.000001)
    idle = TubeCommand(p_mw=(0,), q_mvar=(0,))
    storage = TubeStorage(
        resource_id="pcs",
        energy_mwh=PowerInterval(low=0.2, high=1.8),
        eta_charge=0.95,
        eta_discharge=0.95,
    )
    return UnifiedDomain(
        version="unified-single-v9",
        research=SingleResearchPolicy(
            finite_backup_ac_bisections=5, pace_finite_energy_return=pace
        ),
        network=network(),
        devices=MultiDeviceModel(
            resources=(
                TubeResource(
                    resource_id="pcs",
                    bus="1",
                    kind="storage",
                    p=PowerInterval(low=-1, high=1),
                    q=zero,
                    s_mva=1,
                    alpha_p=1,
                    ramp_p_mw=1,
                ),
            ),
            alpha_q=1,
            aggregate_q_ramp_mvar=0,
            step_minutes=1,
            storages=(storage,),
            context_id="paced-return",
        ),
        forecasts=(
            SingleForecastEnvelope(
                loads=(
                    BoundedBusLoad(bus="0", p_mw=zero, q_mvar=zero),
                    BoundedBusLoad(bus="1", p_mw=PowerInterval(low=1.5, high=1.5), q_mvar=zero),
                ),
                generation=(),
            ),
        )
        * 6,
        terminal_command=idle,
        finite_backup=FiniteBackup(
            commands=(idle,) * 6,
            checkpoints=(StorageEnergyCheckpoint("pcs", 6, limits.low, limits.high),),
        ),
        p_band_mw=0.1,
        q_band_mvar=0.1,
        response_steps=2,
        context_id="paced-return",
        energy_task=TerminalEnergyTask(
            task_id="terminal",
            deadline_step=6,
            energy_mwh=limits,
            source="test",
            resource_id="pcs",
        ),
    )


def _state(energy: float) -> MultiDeviceState:
    return MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={"pcs": energy})


def test_paced_finite_return_preserves_the_checkpoint_after_a_fixed_prefix():
    initial = point_box(_state(0.97))
    fixed = TubeCommand(p_mw=(0,), q_mvar=(0,))
    with pytest.raises(ValueError, match="第 6 分钟"):
        certify_unified_plan(_domain(pace=False), initial, 1, (fixed,))

    domain = _domain(pace=True)
    proof = certify_unified_plan(domain, initial, 1, (fixed,))
    assert proof.commands[0] == fixed
    assert proof.commands[1].p_mw[0] < 0
    assert proof.task_continuation is not None
    assert proof.task_continuation.task.deadline_step == 6
    assert proof.task_continuation.deadline_energy_mwh.contains(1)
    assert certify_unified_plan(domain, initial, 1, (fixed,)) == proof


def test_paced_finite_return_rejects_an_unreachable_checkpoint():
    with pytest.raises(ValueError, match="第 6 分钟"):
        certify_unified_plan(_domain(pace=True), point_box(_state(0.8)), 2)


def test_held_finite_return_charges_without_alternating_commands():
    domain = _domain(pace=True)
    resource = domain.devices.resources[0].model_copy(update={"alpha_p": 0.4})
    domain = domain.model_copy(
        update={
            "devices": domain.devices.model_copy(update={"resources": (resource,)}),
            "research": domain.research.model_copy(
                update={"finite_energy_return_schedule": "held_power"}
            ),
        }
    )
    actual = _state(0.98).model_copy(update={"p_mw": (0.077,)})
    proof = certify_unified_plan(domain, point_box(actual), 2)
    assert proof.task_continuation is not None
    assert proof.task_continuation.deadline_energy_mwh.contains(1)
    commands = tuple(command.p_mw[0] for command in proof.commands)
    assert len(set(commands)) == 1
    assert commands[0] < 0


def _domain_with_pv(availability, demand=(1.5,) * 6):
    base = _domain(pace=False)
    zero = PowerInterval(low=0, high=0)
    pv = TubeResource(
        resource_id="pv", bus="1", kind="pv", p=PowerInterval(low=0, high=1), q=zero,
        s_mva=1.1, alpha_p=0.5, ramp_p_mw=0.22,
    )
    domain = base.model_copy(update={
        "devices": base.devices.model_copy(update={"resources": (*base.devices.resources, pv)}),
        "forecasts": tuple(
            row.model_copy(update={
                "generation": (FirmGeneration(resource_id="pv", minimum_available_mw=cap),),
                "loads": (
                    row.loads[0],
                    row.loads[1].model_copy(update={"p_mw": PowerInterval(low=p, high=p)}),
                ),
            })
            for row, cap, p in zip(base.forecasts, availability, demand, strict=True)
        ),
        "terminal_command": TubeCommand(p_mw=(0, 0), q_mvar=(0, 0)),
        "finite_backup": None,
    })
    assert base.finite_backup is not None
    return domain, base.finite_backup.checkpoints


@pytest.mark.parametrize(("power", "energy", "firm", "eligible"), [
    (0, 1, 0.9, True), (0.01, 1, 0.9, False), (0, 0.98, 0.9, False), (0, 1, 0, False),
])
def test_renewable_balancing_needs_idle_on_target_inventory_and_firm_power(power, energy, firm, eligible):
    domain, _ = _domain_with_pv((1, 1, firm, 1, 1, 1))
    assert "preserve_idle_inventory" not in domain.research.model_dump()
    opening = point_box(MultiDeviceState(p_mw=(power, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": energy}))
    assert renewable_regulators(domain, opening, 0, 3) == ()
    domain = domain.model_copy(update={
        "research": domain.research.model_copy(update={"preserve_idle_inventory": True}),
        "economic_objective": "purchased_energy",
    })
    ranked = renewable_regulators(domain, opening, 0, 3)
    assert ranked == ((1,) if eligible else ())
    options = allocation_options(domain, (0, None), ranked)
    assert len(options) <= domain.research.allocation_search_budget
    assert len(set(options)) == len(options)
    if eligible:
        assert options[3] == (1, None, False, True)


def test_renewable_balancing_preserves_original_planner_command_for_admission():
    domain, _ = _domain_with_pv((1,) * 6)
    domain = domain.model_copy(update={
        "research": domain.research.model_copy(update={"preserve_idle_inventory": True}),
        "economic_objective": "purchased_energy",
    })
    opening = point_box(MultiDeviceState(p_mw=(0, 0.3), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1}))
    original = TubeCommand(p_mw=(0.05, 0.25), q_mvar=(0, 0))
    plan = _certify_strategy(domain, opening, 0, 3, 2, (1.2, 0), original, construction=3)
    assert plan.tracking is not None and plan.tracking.nominal == original
    assert all(row.p_mw[0] == 0 and row.p_mw[1] > 0.25 for row in plan.commands[:3])


@pytest.mark.parametrize(
    ("initial_pv", "availability", "last_availability"),
    (
        (0.8, (1, 1, 1, 0.3, 0.3, 0.3), 0.3),
        (0.0001, (0.02, 0, 0, 0, 0, 0), 0.0),
    ),
    ids=("braking", "settling-to-zero"),
)
def test_linear_finite_backup_brakes_before_availability_drop_and_keeps_storage_return(
    initial_pv, availability, last_availability,
):
    domain, checkpoints = _domain_with_pv(availability)
    initial = MultiDeviceState(p_mw=(0, initial_pv), q_mvar=(0, 0), storage_energy_mwh={"pcs": 0.98})
    prepared = build_linear_finite_backup(domain, initial, checkpoints, solve_linear_dispatch)
    assert prepared.finite_backup is not None
    assert prepared.finite_backup.source == "linear_ac_dispatch"
    assert not prepared.finite_backup.anticipates_load_drops
    assert domain.finite_backup is None
    commands = prepared.finite_backup.commands
    assert commands[0].p_mw[1] < initial.p_mw[1]
    assert all(command.p_mw[1] <= last_availability for command in commands[3:])
    charge = {command.p_mw[0] for command in commands}
    assert len(charge) == 1 and charge.pop() < 0
    proof = certify_unified_plan(prepared, point_box(initial), 0)
    assert proof.commands == commands
    assert proof.task_continuation is not None
    assert proof.task_continuation.deadline_energy_mwh.contains(1)

    assessment = audit_finite_forecast(prepared, point_box(initial), (0,))
    assert assessment.minutes == 6
    assert assessment.purchase_mwh.low > 0
    assert assessment.receiving[0].minimum_receiving_mw > 0
    assert assessment.receiving[0].first_unproven_minute is None


def test_linear_finite_backup_reserves_import_before_a_known_load_drop():
    domain, checkpoints = _domain_with_pv((1,) * 6, (1.25,) + (0.62,) * 5)
    initial = MultiDeviceState(p_mw=(0, 0.7), q_mvar=(0, 0), storage_energy_mwh={"pcs": 0.98})
    prepared = build_linear_finite_backup(domain, initial, checkpoints, solve_linear_dispatch)
    assert prepared.finite_backup is not None
    assert prepared.finite_backup.anticipates_load_drops
    proof = certify_unified_plan(prepared, point_box(initial), 0)
    assert proof.task_continuation is not None
    assert proof.task_continuation.deadline_energy_mwh.contains(1)


def test_linear_backup_retries_headroom_after_candidate_fails_ac_import():
    domain, checkpoints = _domain_with_pv((1,) * 6, (0.5,) * 6)
    initial = MultiDeviceState(p_mw=(0, 0.31), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    first_floors: list[float] = []

    def solve(inputs):
        if inputs.forecast_step == 0:
            first_floors.append(inputs.candidate_import_floor_mw)
            if len(first_floors) == 1:
                return TubeCommand(p_mw=(0, 0.65), q_mvar=(0, 0))
        return solve_linear_dispatch(inputs)

    prepared = build_linear_finite_backup(domain, initial, checkpoints, solve, preferred_headroom_scale=0.25)
    assert first_floors == pytest.approx((0.135, 0.1875))
    proof = certify_unified_plan(prepared, point_box(initial), 0)
    assert proof.commands[0].p_mw[1] < 0.65


def test_finite_held_load_switch_checks_each_side_at_its_own_time():
    domain, checkpoints = _domain_with_pv((1,) * 6, (0.8,) + (0.3,) * 5)
    initial = MultiDeviceState(p_mw=(0, 0.38), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    idle = domain.terminal_command
    backup = FiniteBackup(commands=(idle,) * 6, checkpoints=checkpoints)
    policy = SingleResearchPolicy(
        forecast_interpolation="hold",
        track_outgoing_load_envelope=True,
        within_step_disturbance="bounded_load_change",
        finite_backup_ac_bisections=5,
    )
    combined = domain.model_copy(update={"finite_backup": backup, "research": policy})
    with pytest.raises(ValueError, match="PCC import envelope"):
        certify_unified_plan(combined, point_box(initial), 0)

    switched = combined.model_copy(
        update={
            "research": SingleResearchPolicy.model_validate(
                {**policy.model_dump(), "check_finite_load_switch": True}
            )
        }
    )
    assert certify_unified_plan(switched, point_box(initial), 0).commands == backup.commands

    disallowed = TubeCommand(p_mw=(0, 0.36), q_mvar=(0, 0))
    unsafe = switched.model_copy(
        update={"finite_backup": backup.model_copy(update={"commands": (disallowed,) + (idle,) * 5})}
    )
    with pytest.raises(ValueError, match="AC at load switch: PCC import envelope"):
        certify_unified_plan(unsafe, point_box(initial), 0)


def test_forecast_audit_detects_feeder_export_on_right_of_held_load_switch():
    domain, checkpoints = _domain_with_pv((1,) * 6, (0.8,) + (0.3,) * 5)
    original = domain.network
    second_branch = original.branches[0].model_copy(update={"child": 2})
    radial = original.model_copy(update={
        "buses": (*original.buses, "2"),
        "branches": (*original.branches, second_branch),
        "shunt_q_mvar": (*original.shunt_q_mvar, 0),
    })
    second_feeder = BoundedBusLoad(
        bus="2", p_mw=PowerInterval(low=0.8, high=0.8), q_mvar=PowerInterval(low=0, high=0)
    )
    initial = MultiDeviceState(p_mw=(0, 0.38), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    first = TubeCommand(p_mw=(0, 0.36), q_mvar=(0, 0))
    prepared = domain.model_copy(update={
        "network": radial,
        "forecasts": tuple(row.model_copy(update={"loads": (*row.loads, second_feeder)}) for row in domain.forecasts),
        "finite_backup": FiniteBackup(commands=(first,) + (domain.terminal_command,) * 5, checkpoints=checkpoints),
        "research": SingleResearchPolicy(
            forecast_interpolation="hold", track_outgoing_load_envelope=True,
            within_step_disturbance="bounded_load_change", check_finite_load_switch=True,
        ),
    })
    affected, unaffected = audit_finite_forecast(prepared, point_box(initial), (0, 1)).receiving
    assert affected.first_unproven_minute == 1
    minute, bound = affected.unproven_minute_bounds_mw[0]
    assert minute == 1
    assert bound == pytest.approx(0.3 - (0.38 + 0.36) / 2)
    assert unaffected.unproven_minutes == 0
    # Also enforce the same physical direction with no finite plan attached.
    rolling = prepared.model_copy(update={
        "finite_backup": None, "research": SingleResearchPolicy(forecast_interpolation="linear"),
    })
    assert "receiving_branches" not in rolling.model_dump()
    state = point_box(initial)
    forecast = rolling.forecasts[1]
    assert unified_network_box(rolling, state, forecast).certified
    scoped = rolling.model_copy(update={"receiving_branches": (0, 1)})
    assert UnifiedDomain.model_validate_json(scoped.model_dump_json()).execution_receiving_branches == (0, 1)
    for reuse in (True, False):
        result = unified_network_box(scoped, state, forecast, reusable=reuse)
        assert not result.certified
        assert "branch 0 receiving power unproven" in result.reason
    other = rolling.model_copy(update={"receiving_branches": (1,)})
    assert unified_network_box(other, state, forecast).certified


def test_held_renewable_switch_allows_braking_on_the_outgoing_availability():
    domain, checkpoints = _domain_with_pv((0.8,) + (0.3,) * 5)
    initial = MultiDeviceState(p_mw=(0, 0.45), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    braking = TubeCommand(p_mw=(0, 0.05), q_mvar=(0, 0))
    backup = FiniteBackup(commands=(braking,) + (domain.terminal_command,) * 5, checkpoints=checkpoints)
    policy = SingleResearchPolicy(forecast_interpolation="hold", within_step_disturbance="bounded_load_change")
    legacy = domain.model_copy(update={"research": policy, "finite_backup": backup})
    with pytest.raises(ValueError):
        certify_unified_plan(legacy, point_box(initial), 0)

    switched = legacy.model_copy(update={"research": SingleResearchPolicy.model_validate({
        **policy.model_dump(), "separate_held_renewable_availability": True,
    })})
    proof = certify_unified_plan(switched, point_box(initial), 0)
    assert proof.commands == backup.commands
    too_slow = TubeCommand(p_mw=(0, 0.25), q_mvar=(0, 0))
    unsafe = switched.model_copy(update={
        "finite_backup": backup.model_copy(update={"commands": (too_slow, *backup.commands[1:])}),
    })
    with pytest.raises(ValueError):
        certify_unified_plan(unsafe, point_box(initial), 0)

    left = ExternalSample(load_p_mw=(0, 1.5), load_q_mvar=(0, 0), available_mw=(0, 0.8))
    right = left.model_copy(update={"available_mw": (0, 0.3)})
    cycle = ExternalCycle(
        start_second=0, bus_ids=domain.network.buses, resource_ids=("pcs", "pv"),
        policy=SecondInputPolicy(), source="captured_profile_with_native_variation",
        source_sha256="held-test", samples=(left,) * 60 + (right,),
    )
    controller = UnifiedSingleController(switched, initial)
    step = controller.advance(
        switched.forecasts[0], context_id=switched.context_id, target=(0, 0),
        proposal=None, external=cycle, sample_step_seconds=1,
    )
    assert step.external_continuation == "certified", step.external_failure
    assert step.simulation is not None
    assert all(step.simulation.interval_certified)
    assert step.simulation.device.samples[-1].state.p_mw[1] == pytest.approx(0.25)

    shortfall = right.model_copy(update={"available_mw": (0, 0.28)})
    rejected = UnifiedSingleController(switched, initial).advance(
        switched.forecasts[0], context_id=switched.context_id, target=(0, 0), proposal=None,
        external=cycle.model_copy(update={"samples": (*cycle.samples[:-1], shortfall)}),
        sample_step_seconds=1,
    )
    assert rejected.external_continuation != "certified"
    assert "renewable availability left the declared forecast envelope" in rejected.external_failure


def test_held_storage_return_brakes_at_the_inventory_turning_point():
    domain = _domain(pace=False)
    device = domain.devices.resources[0].model_copy(update={"alpha_p": 0.5, "ramp_p_mw": 0.2})
    model = domain.devices.model_copy(update={"resources": (device,)})
    assert isinstance(model, MultiDeviceModel)
    initial = MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={"pcs": 0.31})
    target = {"pcs": PowerInterval(low=0.245, high=0.245)}
    hold = (TubeCommand(p_mw=(0,), q_mvar=(0,)),) * 12

    for braking, expected_stopped in ((frozenset(), False), (frozenset({"pcs"}), True)):
        commands = held_energy_return_commands(model, initial, hold, target, brake_at_boundary=braking)
        state = initial
        for command in commands:
            certify_device_transition(model, point_box(state), command)
            state = propagate_device_command(model, state, command)
        assert isinstance(state, MultiDeviceState)
        assert state.storage_energy_mwh["pcs"] == pytest.approx(0.245, abs=1e-10)
        if expected_stopped:
            assert state.p_mw[0] == pytest.approx(0, abs=1e-10)
        else:
            assert state.p_mw[0] > 0.2

    moving = initial.model_copy(update={"p_mw": (0.8,)})
    with pytest.raises(ValueError, match="cannot reach zero"):
        held_energy_return_commands(model, moving, hold[:1], target, brake_at_boundary=frozenset({"pcs"}))


def test_linear_finite_backup_certifies_scheduled_storage_with_the_original_deadline():
    domain, checkpoints = _domain_with_pv((1,) * 6)
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    storage_path = (0.1, 0, -0.1 / 0.95**2, 0, 0, 0)
    prepared = build_linear_finite_backup(
        domain,
        initial,
        checkpoints,
        solve_linear_dispatch,
        storage_active_commands_mw={"pcs": storage_path},
    )
    proof = certify_unified_plan(prepared, point_box(initial), 0)
    assert tuple(command.p_mw[0] for command in proof.commands) == storage_path
    assert proof.task_continuation is not None
    assert proof.task_continuation.deadline_energy_mwh.contains(1)

    with pytest.raises(ValueError, match="第 6 分钟"):
        build_linear_finite_backup(
            domain,
            initial,
            checkpoints,
            solve_linear_dispatch,
            storage_active_commands_mw={"pcs": (0.1,) * 6},
        )


@pytest.mark.parametrize("incumbent_already_economic", (False, True))
def test_preferred_finite_backup_requires_separated_purchase_envelopes(incumbent_already_economic):
    domain, checkpoints = _domain_with_pv((1,) * 6)
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    commands = (domain.terminal_command,) * len(domain.forecasts)
    if incumbent_already_economic:
        alternative = build_linear_finite_backup(domain, initial, checkpoints, solve_linear_dispatch)
        assert alternative.finite_backup is not None
        commands = alternative.finite_backup.commands
    incumbent = FiniteBackup(commands=commands, checkpoints=checkpoints)
    reference = domain.model_copy(update={"finite_backup": incumbent})

    chosen = prefer_economic_finite_backup(reference, initial, solve_linear_dispatch)

    if incumbent_already_economic:
        assert chosen is reference
    else:
        assert chosen.finite_backup is not None
        assert chosen.finite_backup.source == "linear_ac_dispatch"
        comparison = chosen.finite_backup.purchase_comparison
        assert comparison is not None
        assert 0 < comparison.selected_mwh.high < comparison.reference_mwh.low
        assert certify_unified_plan(chosen, point_box(initial), 0).task_continuation is not None
        assert reference.finite_backup == incumbent


def test_linear_candidate_respects_a_receiving_terminal_floor():
    domain, checkpoints = _domain_with_pv((1,) * 6)
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})

    def solve(inputs):
        return solve_linear_dispatch(replace(inputs, candidate_receiving_floors=((0, 1.2),)))

    prepared = build_linear_finite_backup(domain, initial, checkpoints, solve)
    proof = certify_unified_plan(prepared, point_box(initial), 0)
    # In this two-bus network, receiving-end MW equals the single load minus PV output.
    assert proof.terminal.p_mw[1].high == pytest.approx(0.3, abs=1e-5)


@pytest.mark.parametrize(
    ("slack_voltage", "force_invalid_trial", "reject_buffered_plan", "expect_improvement"),
    (
        (1.0495, False, False, True),
        (1.0495, True, False, False),
        (1.0491, False, False, False),
        (1.0495, False, True, False),
        (1.0495, True, True, False),
    ),
)
def test_renewable_only_backup_uses_voltage_limit_after_independent_purchase_and_safety_checks(
    slack_voltage, force_invalid_trial, reject_buffered_plan, expect_improvement,
):
    domain, _ = _domain_with_pv((1,) * 6)
    idle = TubeCommand(p_mw=(0,), q_mvar=(0,))
    domain = domain.model_copy(update={
        "network": domain.network.model_copy(update={"slack_voltage_pu": slack_voltage}),
        "devices": domain.devices.model_copy(update={"resources": domain.devices.resources[1:], "storages": ()}),
        "terminal_command": idle,
        "energy_task": None,
    })
    initial = MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={})
    tried_limit = False

    def solve(inputs: LinearDispatchInput) -> TubeCommand:
        nonlocal tried_limit
        if inputs.candidate_voltage_margin_pu == 0:
            tried_limit = True
            if force_invalid_trial:
                return TubeCommand(p_mw=(5,), q_mvar=(0,))
        elif reject_buffered_plan:
            raise ValueError("buffered voltage bounds do not admit a candidate")
        return solve_linear_dispatch(inputs)

    if force_invalid_trial and reject_buffered_plan:
        with pytest.raises(ValueError, match="at physical voltage limits"):
            prefer_economic_finite_backup(domain, initial, solve, receiving_branches=(0,))
        assert tried_limit
        return
    selected = prefer_economic_finite_backup(domain, initial, solve, receiving_branches=(0,))

    assert tried_limit
    backup = selected.finite_backup
    assert backup is not None
    assert backup.receiving_planning_margin_mw == 0.004
    assert backup.required_receiving_branches == (0,)
    assert selected.network == domain.network
    forecast = audit_finite_forecast(selected, point_box(initial), (0,))
    assert forecast.receiving[0].unproven_minutes == 0
    if not expect_improvement:
        assert backup.purchase_comparison is None
    else:
        comparison = backup.purchase_comparison
        assert comparison is not None
        assert forecast.purchase_mwh == comparison.selected_mwh
        assert comparison.selected_mwh.high < comparison.reference_mwh.low


def test_linear_backup_respects_the_declared_pcc_power_factor_assessment_clock():
    domain, checkpoints = _domain_with_pv((1,) * 6)
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    reactive = PowerInterval(low=1, high=1)
    domain = domain.model_copy(update={
        "forecasts": tuple(row.model_copy(update={
            "loads": (row.loads[0], row.loads[1].model_copy(update={"q_mvar": reactive})),
        }) for row in domain.forecasts),
    })
    with pytest.raises(ValueError, match="Infeasible"):
        build_linear_finite_backup(domain, initial, checkpoints, solve_linear_dispatch)

    daily_metering = domain.model_copy(update={
        "network": domain.network.model_copy(update={"enforce_power_factor": False}),
    })
    prepared = prefer_economic_finite_backup(
        daily_metering, initial, solve_linear_dispatch, receiving_branches=(0,),
        checkpoints_without_reference=checkpoints,
    )
    proof = certify_unified_plan(prepared, point_box(initial), 0)
    assert proof.terminal.p_mw[1].high < 1e-5
    assert audit_finite_forecast(prepared, point_box(initial), (0,)).receiving[0].unproven_minutes == 0


@pytest.mark.parametrize("reject_following_response", [False, True])
@pytest.mark.parametrize("bounded_change", [False, True])
def test_renewable_backup_prepares_voltage_ahead_of_a_held_load_change(reject_following_response, bounded_change):
    base, _ = _domain_with_pv((1,) * 6, (1.5,) * 3 + (1.2,) * 3)
    svg = TubeResource(
        resource_id="svg", bus="1", kind="svg", p=PowerInterval(low=0, high=0),
        q=PowerInterval(low=-0.5, high=0.5), s_mva=0.5, alpha_p=1, ramp_p_mw=0,
    )
    domain = base.model_copy(update={
        "devices": base.devices.model_copy(update={
            "resources": (base.devices.resources[1], svg),
            "storages": (),
            "aggregate_q_ramp_mvar": 0.25,
        }),
        "research": SingleResearchPolicy(
            forecast_interpolation="hold", track_outgoing_load_envelope=bounded_change,
            within_step_disturbance="bounded_load_change" if bounded_change else "zero_order_hold",
            check_finite_load_switch=bounded_change,
        ),
        "energy_task": None,
    })
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={})
    guards: dict[int, float] = {}
    following_steps: set[int] = set()

    def solve(inputs: LinearDispatchInput) -> TubeCommand:
        upper = inputs.network.voltage_max_pu
        if inputs.following_voltage_response is not None:
            following_steps.add(inputs.forecast_step)
            assert inputs.following_voltage_response.intercept != inputs.network.intercept
            assert inputs.candidate_voltage_margin_pu > 0
            if reject_following_response:
                raise ValueError("the candidate under the following load could not be found")
        elif upper < domain.network.voltage_max_pu:
            guards[inputs.forecast_step] = upper
        elif inputs.forecast_step == 2:
            raise ValueError("the upcoming load change needs advance voltage preparation")
        return solve_linear_dispatch(inputs)

    selected = prefer_economic_finite_backup(domain, initial, solve, receiving_branches=(0,))

    assert following_steps == {2}
    if reject_following_response:
        assert list(guards) == [1, 2]
        assert guards[2] < guards[1] < domain.network.voltage_max_pu
    else:
        assert not guards
    assert selected.network == domain.network
    audit = audit_finite_forecast(selected, point_box(initial), (0,))
    assert audit.minutes == 6 and audit.receiving[0].unproven_minutes == 0


@pytest.mark.parametrize("rating, impossible", [(0.75, True), (1.5, False)])
def test_startup_distinguishes_a_lossless_branch_deficit_from_recoverable_overload(rating, impossible):
    domain, _ = _domain_with_pv((1,) * 6, (2.,) * 6)
    line = domain.network.branches[0].model_copy(update={"rating_mva": rating})
    grid = domain.network.model_copy(update={"branches": (line,)})
    domain = domain.model_copy(update={"network": grid})
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    fixed = InitialSources(p_mw="specified", q_mvar="specified")
    startup = StartupInputs(
        domain, domain.forecasts[0], initial, ((0, 0), (0, 0), (0, 1), (0, 0)), (0, 0, 0, 0),
        {"pcs": fixed, "pv": InitialSources(p_mw="computed", q_mvar="specified")},
    )
    calls = []

    def search(seed, bounds, margins):
        calls.append(bounds)
        return seed + 1, "full output", {}

    states, checks = initialize_fleets((startup,), 1, None, pytest.fail, search)
    if impossible:
        assert not calls and states == (initial,) and not checks[0].certified
        assert "250000 W" in checks[0].reason and "0 → 1" in checks[0].reason
    else:
        assert calls and checks[0].certified and states[0].p_mw == (0, 1)


def test_startup_local_export_is_blocked_even_if_total_pcc_imports():
    domain, _ = _domain_with_pv((1,) * 6, (0.4,) * 6)
    row = domain.forecasts[0]
    root = row.loads[0].model_copy(update={"p_mw": PowerInterval(low=1, high=1)})
    observed = row.model_copy(update={"loads": (root, row.loads[1])})
    seed = MultiDeviceState(p_mw=(0, 0.8), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    assert unified_network_box(domain, point_box(seed), observed).certified
    scoped = domain.model_copy(update={"receiving_branches": (0,)})
    fixed = InitialSources(p_mw="specified", q_mvar="specified")
    startup = StartupInputs(
        scoped, observed, seed, ((0, 0), (0, 0), (0.8, 0.8), (0, 0)), (0, 0, 0.8, 0),
        {"pcs": fixed, "pv": fixed},
    )
    states, checks = initialize_fleets((startup,), 1, None, pytest.fail, pytest.fail)
    assert states == (seed,) and not checks[0].certified
    adjustable = replace(
        startup, bounds=((0, 0), (0, 0), (0, 1), (0, 0)),
        sources={"pcs": fixed, "pv": InitialSources(p_mw="computed", q_mvar="specified")},
    )
    states, checks = initialize_fleets((adjustable,), 1, None, pytest.fail, pytest.fail)
    assert checks[0].certified and states[0].p_mw[1] <= 0.4
    assert states[0].storage_energy_mwh == seed.storage_energy_mwh


@pytest.mark.parametrize("retry", [True, False])
def test_congested_metered_opening_tries_reserve_with_a_physical_limit_fallback(retry):
    domain, _ = _domain_with_pv((1,) * 6, (2.,) * 6)
    line = domain.network.branches[0].model_copy(update={"rating_mva": 1.5})
    grid = domain.network.model_copy(update={"branches": (line,)})
    domain = domain.model_copy(update={"network": grid, "receiving_branches": (0,)})
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    startup = StartupInputs(
        domain, domain.forecasts[0], initial, ((0, 0), (0, 0), (0, 1), (0, 0)), (0, 0, 0, 0),
        {"pcs": InitialSources(p_mw="specified", q_mvar="specified"),
         "pv": InitialSources(p_mw="computed", q_mvar="specified")},
    )
    margins_seen = []

    def search(seed, bounds, margins):
        margins_seen.append(margins(seed + 1)[-1])
        if retry and len(margins_seen) == 1:
            return seed, "infeasible point", {}
        return seed + 1, "full output", {}

    states, checks = initialize_fleets((startup,), 2, None, pytest.fail, search)
    assert checks[0].certified and states[0].p_mw == (0, 1)
    if retry:
        assert len(margins_seen) == 2
        assert margins_seen[-1] - margins_seen[0] == pytest.approx(.01)
        assert "branch_rating_fraction" not in checks[0].search_settings
    else:
        assert len(margins_seen) == 1 and checks[0].search_settings["branch_rating_fraction"] == .99


def test_backup_retries_with_local_drop_reserve_when_ordinary_dispatch_fails():
    domain, checkpoints = _domain_with_pv((1,) * 6, (1.5, 1.5) + (1.35,) * 4)
    domain = domain.model_copy(update={"research": domain.research.model_copy(update={
        "forecast_interpolation": "hold", "track_outgoing_load_envelope": True,
        "within_step_disturbance": "bounded_load_change",
    })})
    initial = MultiDeviceState(p_mw=(0, 0.6), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    attempted = []

    def solve(inputs):
        if inputs.forecast_step == 1:
            floor = dict(inputs.candidate_receiving_floors)[0]
            attempted.append(floor)
            if floor < 0.12:
                raise ValueError("insufficient local headroom")
        return solve_linear_dispatch(inputs)

    prepared = prefer_economic_finite_backup(
        domain, initial, solve, receiving_branches=(0,), checkpoints_without_reference=checkpoints,
    )
    assert attempted[0] < 0.12 and attempted[-1] >= 0.15
    assert prepared.finite_backup is not None
    assert prepared.finite_backup.checkpoints == checkpoints
    assert audit_finite_forecast(prepared, point_box(initial), (0,)).receiving[0].unproven_minutes == 0


def test_directional_backup_brakes_to_the_incoming_renewable_limit_at_held_switch():
    domain, checkpoints = _domain_with_pv((1, 0.45, 0.45, 0.45, 0.45, 0.45))
    domain = domain.model_copy(update={"research": domain.research.model_copy(update={
        "forecast_interpolation": "hold", "track_outgoing_load_envelope": True,
        "within_step_disturbance": "bounded_load_change",
    })})
    initial = MultiDeviceState(p_mw=(0, 0.6), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    prepared = prefer_economic_finite_backup(
        domain, initial, solve_linear_dispatch, receiving_branches=(0,),
        checkpoints_without_reference=checkpoints,
    )
    assert prepared.research.separate_held_renewable_availability
    assert prepared.finite_backup is not None
    first = propagate_device_command(
        device_model_at(prepared, 0), initial, prepared.finite_backup.commands[0],
    )
    assert first.p_mw[1] <= 0.45
    assert audit_finite_forecast(prepared, point_box(initial), (0,)).receiving[0].unproven_minutes == 0


@pytest.mark.parametrize("limit", [0.465, 0.459])
def test_rapid_held_drop_uses_available_ramp_but_never_exceeds_it(limit):
    domain, checkpoints = _domain_with_pv((1., 1., limit, limit, limit, limit))
    domain = domain.model_copy(update={"research": domain.research.model_copy(update={
        "forecast_interpolation": "hold", "track_outgoing_load_envelope": True,
        "within_step_disturbance": "bounded_load_change",
    })})
    initial = MultiDeviceState(p_mw=(0, 0.9), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})

    def build():
        return prefer_economic_finite_backup(
            domain, initial, solve_linear_dispatch, receiving_branches=(0,),
            checkpoints_without_reference=checkpoints,
        )

    if limit < .9 - 2 * .22:
        with pytest.raises(ValueError, match="movement"):
            build()
        return
    prepared = build()
    assert prepared.finite_backup is not None
    state = initial
    for minute, command in enumerate(prepared.finite_backup.commands[:2]):
        after = propagate_device_command(device_model_at(prepared, minute), state, command)
        assert 0 <= state.p_mw[1] - after.p_mw[1] <= .22
        state = after
    assert state.p_mw[1] <= limit
    assert audit_finite_forecast(prepared, point_box(initial), (0,)).receiving[0].unproven_minutes == 0


def test_directional_job_tries_a_larger_planning_margin_when_it_has_no_safe_backup():
    domain, checkpoints = _domain_with_pv((1,) * 6)
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    tried: list[float] = []

    def solve(inputs: LinearDispatchInput) -> TubeCommand:
        floor = inputs.candidate_receiving_floors[0][1]
        tried.append(floor)
        if floor < 0.008:
            raise ValueError("fixture lower nominal reserve failed")
        return solve_linear_dispatch(inputs)

    result = prefer_economic_finite_backup(
        domain,
        initial,
        solve,
        receiving_branches=(0,),
        checkpoints_without_reference=checkpoints,
    )
    assert tried[0] == 0.004 and tried[-1] == 0.008
    assert result.finite_backup is not None
    assert result.finite_backup.receiving_planning_margin_mw == 0.008
    assert audit_finite_forecast(result, point_box(initial), (0,)).receiving[0].unproven_minutes == 0


@pytest.mark.parametrize("reject_normal_margin", (False, True))
def test_joint_backup_retries_wider_reference_margin_only_when_needed(reject_normal_margin: bool):
    domain, checkpoints = _domain_with_pv((1,) * 6)
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    domain = domain.model_copy(update={
        "research": domain.research.model_copy(update={
            "forecast_interpolation": "hold",
            "track_outgoing_load_envelope": True,
            "within_step_disturbance": "bounded_load_change",
            "check_finite_load_switch": True,
        }),
        "finite_backup": FiniteBackup(
            commands=(domain.terminal_command,) * len(domain.forecasts),
            checkpoints=checkpoints,
            required_receiving_branches=(0,),
            receiving_planning_margin_mw=0.008,
        ),
    })
    margins: list[float] = []

    def solve(inputs: LinearDispatchInput) -> TubeCommand:
        if inputs.forecast_step == 0:
            floor = inputs.candidate_receiving_floors[0][1]
            margins.append(floor)
            if reject_normal_margin and floor < 0.006:
                raise ValueError("fixture normal margin failed")
        return solve_linear_dispatch(inputs)

    chosen = prefer_feeder_active_backup(domain, initial, {"pcs": 1}, solve_feeder_active_plan, solve)

    assert list(dict.fromkeys(margins)) == pytest.approx(
        [0.004, 0.008] if reject_normal_margin else [0.004]
    )
    backup = chosen.finite_backup
    assert backup is not None
    assert backup.receiving_planning_margin_mw == margins[-1]
    assert backup.purchase_comparison is not None
    assert backup.checkpoints == checkpoints
    assert audit_finite_forecast(chosen, point_box(initial), (0,)).receiving[0].unproven_minutes == 0


@pytest.mark.parametrize("tight_inventory", (False, True))
def test_feeder_backup_uses_an_admissible_storage_margin_with_the_original_inventory(tight_inventory):
    domain, checkpoints = _domain_with_pv((1,) * 6)
    model = domain.devices
    assert isinstance(model, MultiDeviceModel)
    if tight_inventory:
        model = model.model_copy(update={"storages": (model.storages[0].model_copy(update={
            "energy_mwh": PowerInterval(low=0.98, high=1.02),
        }),)})
    domain = domain.model_copy(update={
        "devices": model,
        "research": domain.research.model_copy(update={
            "forecast_interpolation": "hold",
            "track_outgoing_load_envelope": True,
            "within_step_disturbance": "bounded_load_change",
            "check_finite_load_switch": True,
        }),
        "finite_backup": FiniteBackup(
            commands=(domain.terminal_command,) * len(domain.forecasts),
            checkpoints=checkpoints,
            required_receiving_branches=(0,),
        ),
    })
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    tried: list[float] = []

    def solve_active(horizon, state, terminal, settings):
        tried.append(settings.storage_margin_mwh)
        if not tight_inventory and settings.storage_margin_mwh == 0.005:
            raise ValueError("fixture alternative did not produce a numerical candidate")
        return solve_feeder_active_plan(horizon, state, terminal, settings)

    chosen = prefer_feeder_active_backup(domain, initial, {"pcs": 1}, solve_active, solve_linear_dispatch)

    assert tried == [0.03, 0.005]
    assert chosen.devices == model
    assert chosen.finite_backup is not None
    assert chosen.finite_backup.checkpoints == checkpoints
    assert chosen.finite_backup.purchase_comparison is not None
    proof = certify_unified_plan(chosen, point_box(initial), 0)
    assert proof.task_continuation is not None
    assert proof.task_continuation.deadline_energy_mwh.contains(1)


def test_redispatch_window_selection_prefers_the_best_combined_savings() -> None:
    commands = (TubeCommand(p_mw=(0,), q_mvar=(0,)),) * 120
    early = _RedispatchCandidate(0, commands, 0.06)
    middle = _RedispatchCandidate(60, commands, 0.10)
    late = _RedispatchCandidate(120, commands, 0.07)

    assert _select_disjoint_windows([middle, late, early], 2) == (early, late)
    assert _select_disjoint_windows([middle, late, early], 1) == (middle,)


def test_renewable_preferences_choose_the_allocation_without_relaxing_feeder_import():
    domain, checkpoints = _domain_with_pv((1,) * 6)
    second = domain.devices.resources[1].model_copy(update={"resource_id": "pv2"})
    devices = domain.devices.model_copy(update={"resources": (*domain.devices.resources, second)})
    domain = domain.model_copy(update={
        "devices": devices,
        "forecasts": tuple(
            row.model_copy(update={
                "generation": (*row.generation, FirmGeneration(resource_id="pv2", minimum_available_mw=1)),
            })
            for row in domain.forecasts
        ),
        "terminal_command": TubeCommand(p_mw=(0, 0, 0), q_mvar=(0, 0, 0)),
    })
    initial = MultiDeviceState(p_mw=(0, 0, 0), q_mvar=(0, 0, 0), storage_energy_mwh={"pcs": 1})

    def solve(inputs):
        return solve_linear_dispatch(replace(
            inputs,
            candidate_receiving_floors=((0, 1.2),),
            preferred_renewable_endpoints_mw=((1, 0.1), (2, 0.2)),
            renewable_endpoint_weight=0.08,
        ))

    prepared = build_linear_finite_backup(domain, initial, checkpoints, solve)
    assert prepared.finite_backup is not None
    first = propagate_device_command(devices, initial, prepared.finite_backup.commands[0])
    assert first.p_mw == pytest.approx((0, 0.1, 0.2), abs=1e-6)
    assert certify_unified_plan(prepared, point_box(initial), 0).terminal.p_mw[2].high == pytest.approx(0.2)


@pytest.mark.parametrize("required_receiving", (False, True))
def test_linear_backup_tightens_a_branch_when_the_area_can_still_import(required_receiving):
    domain, checkpoints = _domain_with_pv((1,) * 6, (0.5,) * 6)
    edge = domain.network.branches[0]
    network_with_two_feeders = domain.network.model_copy(
        update={
            "buses": ("0", "1", "2"),
            "branches": (edge, edge.model_copy(update={"child": 2})),
            "shunt_q_mvar": (0, 0, 0),
        }
    )
    extra = BoundedBusLoad(
        bus="2", p_mw=PowerInterval(low=0.8, high=0.8), q_mvar=PowerInterval(low=0, high=0)
    )
    domain = domain.model_copy(
        update={
            "network": network_with_two_feeders,
            "forecasts": tuple(
                row.model_copy(update={"loads": (*row.loads, extra)}) for row in domain.forecasts
            ),
        }
    )
    initial = MultiDeviceState(p_mw=(0, 0.42), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})
    first_floors: list[float] = []

    def solve(inputs):
        if inputs.forecast_step == 0:
            first_floors.append(inputs.candidate_receiving_floors[0][1])
            if len(first_floors) == 1:
                return TubeCommand(p_mw=(inputs.storage_command.p_mw[0], 0.62), q_mvar=(0, 0))
        return solve_linear_dispatch(inputs)

    if required_receiving:
        unsafe = TubeCommand(p_mw=(0, 0.62), q_mvar=(0, 0))
        incumbent = FiniteBackup(commands=(unsafe,) * 6, checkpoints=checkpoints)
        original = domain.model_copy(update={"finite_backup": incumbent})
        assert certify_unified_plan(original, point_box(initial), 0).terminal.p_mw[1].low > 0.5
        candidate = prefer_economic_finite_backup(
            original, initial, solve, receiving_branches=(0,),
        )
        assert first_floors == pytest.approx([0.004, 0.025], abs=1e-8)
        assert candidate.finite_backup is not None
        assert candidate.finite_backup.required_receiving_branches == (0,)
        assert candidate.finite_backup.purchase_comparison is None
        scoped = incumbent.model_copy(update={"required_receiving_branches": (0,)})
        with pytest.raises(ValueError, match="branch 0 receiving power unproven"):
            certify_unified_plan(original.model_copy(update={"finite_backup": scoped}), point_box(initial), 0)
    else:
        candidate = build_linear_finite_backup(
            domain, initial, checkpoints, solve,
            storage_active_commands_mw={"pcs": (0.0,) * 6},
            certified_receiving_floors=(((0, 0.0),),) * 6,
        )
        assert first_floors == pytest.approx([0, 0.021], abs=1e-8)
    assert audit_finite_forecast(candidate, point_box(initial), (0,)).receiving[0].unproven_minutes == 0


def test_refined_renewable_rating_recovers_unity_power_factor_capacity():
    domain, checkpoints = _domain_with_pv((1,) * 6)
    storage, pv = domain.devices.resources
    devices = domain.devices.model_copy(
        update={"resources": (storage, pv.model_copy(update={"s_mva": 1}))}
    )
    domain = domain.model_copy(update={"devices": devices})
    initial = MultiDeviceState(p_mw=(0, 0.95), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1})

    def solve_with_refined_limits(inputs):
        return solve_linear_dispatch(replace(inputs, refine_renewable_apparent_power=True))

    standard = build_linear_finite_backup(domain, initial, checkpoints, solve_linear_dispatch)
    refined = build_linear_finite_backup(domain, initial, checkpoints, solve_with_refined_limits)
    standard_end = certify_unified_plan(standard, point_box(initial), 0).terminal
    refined_end = certify_unified_plan(refined, point_box(initial), 0).terminal

    assert standard_end.p_mw[1].high < 0.967
    assert 0.998 < refined_end.p_mw[1].low <= refined_end.p_mw[1].high <= 1


def test_linear_candidate_compensates_reactive_power_at_receiving_terminal():
    domain, checkpoints = _domain_with_pv((1,) * 6)
    svg = TubeResource(
        resource_id="svg",
        bus="1",
        kind="svg",
        p=PowerInterval(low=0, high=0),
        q=PowerInterval(low=-0.4, high=0.4),
        s_mva=0.4,
        alpha_p=1,
        ramp_p_mw=0.001,
    )
    domain = domain.model_copy(
        update={
            "devices": domain.devices.model_copy(
                update={
                    "resources": (*domain.devices.resources, svg),
                    "aggregate_q_ramp_mvar": 0.4,
                }
            ),
            "forecasts": tuple(
                row.model_copy(
                    update={
                        "loads": (
                            row.loads[0],
                            row.loads[1].model_copy(
                                update={"q_mvar": PowerInterval(low=0.2, high=0.2)}
                            ),
                        )
                    }
                )
                for row in domain.forecasts
            ),
            "terminal_command": TubeCommand(p_mw=(0, 0, 0), q_mvar=(0, 0, 0)),
        }
    )
    initial = MultiDeviceState(p_mw=(0, 0, 0), q_mvar=(0, 0, 0), storage_energy_mwh={"pcs": 1})

    def solve(inputs):
        return solve_linear_dispatch(replace(inputs, candidate_receiving_power_factors=((0, 0.98),)))

    prepared = build_linear_finite_backup(domain, initial, checkpoints, solve)
    state = certify_unified_plan(prepared, point_box(initial), 0).terminal
    flow = radial_point_observation(
        domain.network,
        (0, 1.5 - sum(interval.low for interval in state.p_mw)),
        (0, 0.2 - sum(interval.low for interval in state.q_mvar)),
        branch_powers=True,
    )
    p, q = flow.receiving_p_mw[0], flow.receiving_q_mvar[0]
    assert state.q_mvar[2].low > 0.05
    assert (p * p / (p * p + q * q)) ** 0.5 >= 0.9799
