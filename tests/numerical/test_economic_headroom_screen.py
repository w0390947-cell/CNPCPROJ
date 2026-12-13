"""Independent checks for the offline economic headroom relaxation."""

import json
from math import isclose
from pathlib import Path
from typing import Never

import numpy as np
import pytest
from scipy.optimize import OptimizeResult
from scipy.sparse import csr_matrix

from experiments.optimization_goal.archived_renewable_command_audit import (
    audit_renewable_minute_commands,
)
from experiments.optimization_goal.fast_renewable_return import (
    select_renewable_correction,
)
from experiments.optimization_goal.feeder_braking import total_power_before_braking
from experiments.optimization_goal.meter_single_forecast import (
    apply_archived_renewable_path,
)
from experiments.optimization_goal.native_affine_envelopes import (
    affine_upper_limit_vertices,
)
from experiments.optimization_goal.plan_joint_feeder_power import (
    ObservedActiveInputs,
    plan_joint_feeder_power,
)
from experiments.optimization_goal.probe_daily_linear import anticipated_incomer_floors
from experiments.optimization_goal.renewable_redispatch import (
    matches_reference_state,
    redispatch_renewable_window,
)
from experiments.optimization_goal.replay_storage_schedule import (
    replay_active_endpoints,
)
from experiments.optimization_goal.screen_native_headroom import native_purchase_floor
from experiments.optimization_goal.segmented_renewable_return import (
    LossCapLimit,
    SegmentedRenewableCorrection,
    select_segmented_renewable_correction,
)
from experiments.optimization_goal.verified_renewable_replays import (
    ArchivedRenewableCorrection,
    SavedFeedbackDecisions,
    load_verified_renewable_day,
)
from oilfield_energy.modules.dispatch.contracts import CostRates
from oilfield_energy.modules.dispatch.highs import HighsLinearModel
from oilfield_energy.modules.power_flow.api import (
    certify_sampled_ac_window,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import (
    RenewableHoldReplay,
    certify_device_transition,
    point_box,
    propagate_device_command,
    replay_renewable_held_minute,
    sample_device_path,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
    RenewableHoldSchedule,
    TubeCommand,
    TubeResource,
    TubeStorage,
)
from oilfield_energy.modules.studies.api import verify_renewable_held_network
from oilfield_energy.modules.studies.contracts import (
    ExternalCycle,
    ExternalLoad,
    ExternalSample,
    SecondInputPolicy,
)
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile
from oilfield_energy.workflows.single_execution.api import (
    PublishedProfileAxes,
    RenewableForecastAdmission,
    certified_window_purchase_change,
    meter_external_minute,
    run_unified_feedback,
    verify_unified_execution,
)
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    FiniteBackup,
    FirmGeneration,
    PublishedMinuteBounds,
    RenewableMeasurementBasis,
    RenewablePacketProposal,
    RenewableRevisionInput,
    RenewableRevisionSlot,
    SingleForecastEnvelope,
    SingleResearchPolicy,
    TerminalEnergyTask,
    UnifiedDomain,
    UnifiedExecution,
)
from tests.support.ac_envelope import network
from tools.screen_yanan_economic_headroom import (
    SlotStorageSchedule,
    evaluate_dual_bound,
    solve_relaxation,
    solve_slot_relaxation,
)


def _joint_active_feeder_domain() -> UnifiedDomain:
    zero = PowerInterval(low=0, high=0)
    unity = PowerInterval(low=1, high=1)
    idle = TubeCommand(p_mw=(0,), q_mvar=(0,))
    return UnifiedDomain(
        version="unified-single-v9",
        research=SingleResearchPolicy(
            forecast_interpolation="hold",
            check_finite_load_switch=True,
            separate_held_renewable_availability=True,
            track_outgoing_load_envelope=True,
            within_step_disturbance="bounded_load_change",
        ),
        network=network(),
        devices=MultiDeviceModel(
            resources=(
                TubeResource(
                    resource_id="wt",
                    bus="1",
                    kind="wind",
                    p=PowerInterval(low=0, high=1),
                    q=zero,
                    s_mva=1,
                    alpha_p=1,
                    ramp_p_mw=1,
                ),
            ),
            alpha_q=1,
            aggregate_q_ramp_mvar=0,
            step_minutes=1,
            storages=(),
            context_id="joint-feeder",
        ),
        forecasts=tuple(
            SingleForecastEnvelope(
                loads=(
                    BoundedBusLoad(bus="0", p_mw=zero, q_mvar=zero),
                    BoundedBusLoad(bus="1", p_mw=unity, q_mvar=zero),
                ),
                generation=(
                    FirmGeneration(resource_id="wt", minimum_available_mw=available),
                ),
            )
            for available in (1, 0)
        ),
        terminal_command=idle,
        p_band_mw=0.1,
        q_band_mvar=0.1,
        response_steps=1,
        context_id="joint-feeder",
    )


def test_forecast_admission_keeps_the_receiving_boundary_and_deadline():
    domain = _joint_active_feeder_domain()
    model = domain.devices
    assert isinstance(model, MultiDeviceModel)
    state = MultiDeviceState(p_mw=(0.4,), q_mvar=(0.0,), storage_energy_mwh={})
    zero = PowerInterval(low=0.0, high=0.0)
    active = (zero, PowerInterval(low=0.7, high=0.8))
    bounds = PublishedMinuteBounds((active,) * 61, ((zero, zero),) * 61, ((0.2,),) * 61)
    reference = sample_device_path(model, state, TubeCommand(p_mw=(0.4,), q_mvar=(0.0,)))
    assert isinstance(reference, MultiDevicePathTrace)
    admission = RenewableForecastAdmission(
        domain.network, model, (reference, reference), (bounds,) * 3, clock=lambda: 1.0
    )
    proof = admission.certify(None, 0, ((0.2,),) * 121, None)
    assert proof.certified_intervals == 120
    assert proof.receiving_lower_mw[0] >= 0.299999
    limited = domain.network.model_copy(update={"pcc_max_mw": 0.45})
    altered = RenewableForecastAdmission(
        limited, model, (reference, reference), (bounds,) * 3, clock=lambda: 1.0
    )
    with pytest.raises(ValueError, match="forecast interval"):
        altered.certify(None, 0, ((0.2,),) * 121, None)
    with pytest.raises(ValueError, match="exceeded the command deadline"):
        admission.certify(None, 3, ((0.2,),) * 121, 0.0)
    changed = PublishedMinuteBounds(
        ((zero, PowerInterval(low=0.1, high=0.15)),) * 61,
        bounds.reactive,
        bounds.available_lower_mw,
    )
    with pytest.raises(ValueError, match="incoming second 120"):
        admission.certify(None, 0, ((0.2,),) * 121, None, (bounds, bounds, changed))


def test_forecast_admission_checks_real_holds_and_preserves_released_commands() -> None:
    domain = _joint_active_feeder_domain()
    model = domain.devices
    assert isinstance(model, MultiDeviceModel)
    state = MultiDeviceState(p_mw=(0.4,), q_mvar=(0.0,), storage_energy_mwh={})
    restore = TubeCommand(p_mw=(0.4,), q_mvar=(0.0,))
    raise_power = TubeCommand(p_mw=(0.5,), q_mvar=(0.0,))
    reference = sample_device_path(model, state, restore)
    assert isinstance(reference, MultiDevicePathTrace)
    zero = PowerInterval(low=0.0, high=0.0)
    active = (zero, PowerInterval(low=0.8, high=0.9))
    available = ((0.8,),) * 121
    bounds = PublishedMinuteBounds((active,) * 61, ((zero, zero),) * 61, available[:61])
    admission = RenewableForecastAdmission(
        domain.network, model, (reference, reference), (bounds,) * 3, clock=lambda: 1.0,
    )
    retained = RenewableHoldSchedule(
        resource_ids=("wt",), seconds=(0, 60, 120), commands=(raise_power, restore),
    )
    assert admission.certify(retained, 0, available, None).certified_intervals == 120
    revised = RenewableHoldSchedule(
        resource_ids=("wt",), seconds=(0, 60, 90, 120), commands=(raise_power, raise_power, restore),
    )
    assert admission.certify(revised, 60, available, 1.0, retained=retained).certified_intervals == 60
    with pytest.raises(ValueError, match="before its release"):
        admission.certify(revised, 60, available, None)
    edited_history = revised.model_copy(update={"commands": (restore, raise_power, restore)})
    with pytest.raises(ValueError, match="changes an already committed command"):
        admission.certify(edited_history, 60, available, None, retained=retained)
    bad_return = revised.model_copy(update={"commands": (raise_power,) * 3})
    with pytest.raises(ValueError, match="restore the exact retained endpoint"):
        admission.certify(bad_return, 60, available, None, retained=retained)


@pytest.mark.parametrize("forecast_excursion", (False, True))
@pytest.mark.parametrize("live_feedback", (False, True))
@pytest.mark.parametrize("finite_purchase_dispatch", (False, True))
def test_normal_feedback_commits_actual_held_state_and_replays_its_evidence(
    forecast_excursion: bool, live_feedback: bool, finite_purchase_dispatch: bool,
) -> None:
    base = _joint_active_feeder_domain()
    reference = TubeCommand(p_mw=(0.4,), q_mvar=(0.0,))
    domain = base.model_copy(update={
        "forecasts": (base.forecasts[0],) * 3,
        "finite_backup": FiniteBackup(commands=(reference,) * 3),
        "record_pcc_commitments": True,
        "economic_objective": "purchased_energy" if finite_purchase_dispatch else "cost",
        "finite_purchase_dispatch": finite_purchase_dispatch,
    })
    state = MultiDeviceState(p_mw=(0.4,), q_mvar=(0.0,), storage_energy_mwh={})
    zero = PowerInterval(low=0, high=0)
    load = (zero, PowerInterval(low=1, high=1))
    published = PublishedMinuteBounds((load,) * 61, ((zero, zero),) * 61, ((1.0,),) * 61)
    raised = TubeCommand(p_mw=(0.5,), q_mvar=(0.0,))
    schedule = RenewableHoldSchedule(resource_ids=("wt",), seconds=(0, 60, 120), commands=(raised, reference))
    if live_feedback:
        schedule = RenewableHoldSchedule(
            resource_ids=("wt",), seconds=(0, 3, 60, 63, 90, 120),
            commands=(reference, raised, raised, raised, reference),
        )
    basis = RenewableMeasurementBasis(
        disturbance_start_second=0,
        bus_ids=("0", "1"), resource_ids=("wt",),
        active_mw=(0.0, 1.0), reactive_mvar=(0.0, 0.0), renewable_mw=(1.0,),
    )
    packet = RenewablePacketProposal(
        schedule=schedule, forecasts=(published,) * 3,
        revision_slots=(
            RenewableRevisionSlot(observed_second=1, release_second=3),
            RenewableRevisionSlot(observed_second=61, release_second=63),
        ) if live_feedback else (),
        measurement_bases=(basis, basis.model_copy(update={"disturbance_start_second": 60})) if live_feedback else None,
    )
    measured = ExternalSample(load_p_mw=(0.0, 1.0), load_q_mvar=(0.0, 0.0), available_mw=(1.0,))

    def external(minute: int) -> ExternalCycle:
        samples = (measured,) * 61
        if forecast_excursion and minute == 1:
            excursion = measured.model_copy(update={"load_p_mw": (0.0, 1.001)})
            samples = (*samples[:10], excursion, *samples[11:])
        return ExternalCycle(
            start_second=minute * 60, bus_ids=("0", "1"), resource_ids=("wt",),
            policy=SecondInputPolicy(load_fraction=0, renewable_fraction=0),
            source="captured_profile_with_native_variation",
            source_sha256="fixture", samples=samples,
        )

    def propose(_minute: int, _initial: object) -> Never:
        if finite_purchase_dispatch:
            raise AssertionError("finite purchase dispatch requested a rolling tracking target")
        raise ValueError("economic target unavailable in fixture")

    elapsed = 0.0

    def revised(inputs: RenewableRevisionInput) -> RenewableHoldSchedule:
        nonlocal elapsed
        if inputs.slot.release_second == 3:
            newer = TubeCommand(p_mw=(0.6,), q_mvar=(0.0,))
            return inputs.retained.model_copy(update={"commands": (reference, newer, newer, newer, reference)})
        assert inputs.retained.commands[1].p_mw == (0.6,)
        elapsed += 2.1
        late = TubeCommand(p_mw=(0.7,), q_mvar=(0.0,))
        old = inputs.retained.commands
        return inputs.retained.model_copy(update={"commands": (*old[:3], late, reference)})

    result = run_unified_feedback(
        domain, state, total_steps=3, update_steps=3, initial_target=(0.6, 0.0),
        observe=lambda _: domain.forecasts[0], propose=propose, external=external,
        renewable_dispatch=lambda minute, initial, retained: packet if minute == 0 else None,
        renewable_revision=revised if live_feedback else None,
        renewable_clock=lambda: elapsed,
    )
    if finite_purchase_dispatch:
        assert result.target_admission_status == result.tracking_status == "not_applicable"
        assert not result.planning_windows and not result.target_admissions
    if forecast_excursion:
        assert result.status == "unproven"
        assert len(result.steps) == 2
        assert result.steps[-1].external_continuation == "unproven"
        assert "renewable packet load forecast exceeded at second 10" in result.reason
        verify_unified_execution(UnifiedExecution.model_validate_json(result.model_dump_json()))
        return
    assert result.status == "passed", result.reason
    first, second, third = result.steps
    assert first.renewable_packet_admission is not None
    assert first.after.p_mw == ((0.6,) if live_feedback else (0.5,))
    assert second.before == first.after
    assert second.after == third.before == state
    assert first.simulation is not None and second.simulation is not None and third.simulation is not None
    assert first.simulation.method == second.simulation.method == "renewable_held_affine_segments"
    assert third.simulation.method == "analytic_linear_segments"
    assert first.simulation.device.samples[-1].state == second.simulation.device.samples[0].state
    if live_feedback:
        (accepted,) = first.renewable_revisions
        (declined,) = second.renewable_revisions
        assert accepted.status == "adopted" and accepted.proof is not None
        assert accepted.proof.certified_intervals == 117
        assert declined.status == "retained"
        assert declined.elapsed_seconds > declined.slot.budget_seconds
        assert second.simulation.device.samples[30].state.p_mw == (0.6,)
        falsified = accepted.model_copy(update={"elapsed_seconds": accepted.slot.budget_seconds + 0.1})
        forged_row = first.model_copy(update={"renewable_revisions": (falsified,)})
        forged = result.model_copy(update={"steps": (forged_row, second, third)})
        with pytest.raises(ValueError, match="complete, on-time suffix proof"):
            verify_unified_execution(forged)
    assert not any(row.tracking_committed for row in result.steps)
    verify_unified_execution(UnifiedExecution.model_validate_json(result.model_dump_json()))


def test_archived_forecast_decision_must_cover_its_suffix_within_deadline():
    proof = SavedFeedbackDecisions.model_validate(
        {
            "adopted_seconds": (3,),
            "admitted_forecast_ac": {
                3: {
                    "certified_intervals": 117,
                    "ac_requests": 6,
                    "receiving_lower_mw": {"0": 0.003},
                },
            },
            "feedback_elapsed_seconds": {3: 1.99},
        }
    )
    proof.verify(2, {0: 0, 3: 2}, {"0"}, True)
    late = proof.model_copy(update={"feedback_elapsed_seconds": {3: 2.01}})
    with pytest.raises(ValueError, match="exceeded its deadline"):
        late.verify(2, {0: 0, 3: 2}, {"0"}, True)
    shortened = proof.admitted_forecast_ac[3].model_copy(
        update={"certified_intervals": 116}
    )
    incomplete = proof.model_copy(update={"admitted_forecast_ac": {3: shortened}})
    with pytest.raises(ValueError, match="does not prove the remaining receiving path"):
        incomplete.verify(2, {0: 0, 3: 2}, {"0"}, True)


def test_forecast_load_revision_intersects_only_the_observed_suffix():
    domain = _joint_active_feeder_domain()
    model = domain.devices
    assert isinstance(model, MultiDeviceModel)
    axes = PublishedProfileAxes(
        ((0.0,), (1.0,)), ((0.0,), (-0.2,)), {"wt": (0.8,)}, 0, 15
    )
    policy = SecondInputPolicy(load_fraction=0.03)
    nominal = axes.minute(0, model, policy)
    sample = ExternalSample(
        load_p_mw=(0.0, 1.01), load_q_mvar=(0.0, -0.204), available_mw=(0.8,)
    )
    p, q = axes.observed_loads(0, 1, sample, 0, sample, policy)
    revised = nominal.tighten_loads(1, p, q)
    assert revised.active[0] == nominal.active[0]
    assert revised.reactive[0] == nominal.reactive[0]
    assert revised.active[1][1].low > nominal.active[1][1].low
    assert revised.reactive[1][1].high < nominal.reactive[1][1].high
    assert revised.available_lower_mw is nominal.available_lower_mw


def test_renewable_redispatch_holds_feeder_floor_and_restores_terminal_power() -> None:
    base = _joint_active_feeder_domain()
    devices = base.devices.model_copy(
        update={
            "resources": (
                base.devices.resources[0].model_copy(update={"alpha_p": 0.5}),
            )
        }
    )
    domain = base.model_copy(
        update={"devices": devices, "forecasts": (base.forecasts[0],) * 3}
    )
    initial = MultiDeviceState(p_mw=(0.4,), q_mvar=(0,), storage_energy_mwh={})
    command = TubeCommand(p_mw=(0.4,), q_mvar=(0,))
    proposed, gain = redispatch_renewable_window(
        domain,
        0,
        (command, command),
        (initial, initial, initial),
        receiving_margin_mw=0.4,
        solver_seconds=2,
    )
    middle = propagate_device_command(devices, initial, proposed[0])
    terminal = propagate_device_command(devices, middle, proposed[1])
    assert isclose(middle.p_mw[0], 0.6, abs_tol=1e-9)
    assert isclose(terminal.p_mw[0], 0.4, abs_tol=1e-9)
    assert isclose(gain, 0.2 / 60, abs_tol=1e-12)
    with_backup = domain.model_copy(update={"finite_backup": FiniteBackup(commands=(command,) * 3)})
    retained_change = certified_window_purchase_change(with_backup, point_box(initial), 0, (command, command))
    assert retained_change.low == retained_change.high == 0.0
    proposed_change = certified_window_purchase_change(with_backup, point_box(initial), 0, proposed)
    assert proposed_change.high < 0.0
    delayed_change = certified_window_purchase_change(with_backup, point_box(initial), 0, (command, *proposed))
    assert delayed_change == proposed_change


def test_renewable_redispatch_uses_the_larger_reactive_output_on_adjacent_paths() -> (
    None
):
    base = _joint_active_feeder_domain()
    device = base.devices.resources[0].model_copy(
        update={"q": PowerInterval(low=-1, high=1)}
    )
    devices = base.devices.model_copy(
        update={"resources": (device,), "aggregate_q_ramp_mvar": 1}
    )
    domain = base.model_copy(
        update={"devices": devices, "forecasts": (base.forecasts[0],) * 3}
    )
    initial = MultiDeviceState(p_mw=(0.4,), q_mvar=(0,), storage_energy_mwh={})
    first = TubeCommand(p_mw=(0.4,), q_mvar=(0.2,))
    second = TubeCommand(p_mw=(0.4,), q_mvar=(0.8,))
    middle = propagate_device_command(devices, initial, first)
    terminal = propagate_device_command(devices, middle, second)
    proposed, _ = redispatch_renewable_window(
        domain,
        0,
        (first, second),
        (initial, middle, terminal),
        receiving_margin_mw=0.01,
        solver_seconds=2,
    )
    first_proof = certify_device_transition(devices, point_box(initial), proposed[0])
    certify_device_transition(devices, first_proof.endpoint, proposed[1])
    assert isclose(first_proof.endpoint.p_mw[0].high, 0.6, abs_tol=2e-6)
    assert proposed[0].q_mvar == first.q_mvar
    assert proposed[1].q_mvar == second.q_mvar


@pytest.mark.parametrize("protect_mid_window", [False, True])
def test_joint_redispatch_shifts_charging_and_preserves_its_terminal_inventory(
    protect_mid_window: bool,
) -> None:
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    wind = base.devices.resources[0].model_copy(update={"s_mva": 0.7})
    storage = TubeResource(
        resource_id="pcs",
        bus=wind.bus,
        kind="storage",
        p=PowerInterval(low=-1, high=1),
        q=wind.q,
        s_mva=1,
        alpha_p=1,
        ramp_p_mw=1,
    )
    devices = base.devices.model_copy(
        update={
            "resources": (wind, storage),
            "storages": (
                TubeStorage(
                    resource_id="pcs",
                    energy_mwh=PowerInterval(low=0, high=3),
                    eta_charge=0.9,
                    eta_discharge=0.9,
                ),
            ),
        }
    )
    high = base.forecasts[0]
    low = high.model_copy(
        update={
            "loads": (
                high.loads[0],
                high.loads[1].model_copy(
                    update={"p_mw": PowerInterval(low=0.2, high=0.2)}
                ),
            ),
        }
    )
    domain = base.model_copy(
        update={"devices": devices, "forecasts": (low, low, high, high, high)}
    )
    initial = MultiDeviceState(
        p_mw=(0.4, -0.4), q_mvar=(0, 0), storage_energy_mwh={"pcs": 1}
    )
    command = TubeCommand(p_mw=initial.p_mw, q_mvar=initial.q_mvar)
    reference = [initial]
    for _ in range(4):
        advanced = propagate_device_command(devices, reference[-1], command)
        assert isinstance(advanced, MultiDeviceState)
        reference.append(advanced)
    protected = reference[2].storage_energy_mwh["pcs"]
    if protect_mid_window:
        domain = domain.model_copy(
            update={
                "energy_task": TerminalEnergyTask(
                    task_id="middle",
                    deadline_step=2,
                    energy_mwh=PowerInterval(
                        low=protected - 1e-7, high=protected + 1e-7
                    ),
                    source="test",
                    resource_id="pcs",
                )
            }
        )
    _, fixed_gain = redispatch_renewable_window(
        domain,
        0,
        (command,) * 4,
        tuple(reference),
        receiving_margin_mw=0.01,
        solver_seconds=2,
    )
    proposed, joint_gain = redispatch_renewable_window(
        domain,
        0,
        (command,) * 4,
        tuple(reference),
        receiving_margin_mw=0.01,
        solver_seconds=2,
        allow_storage_redistribution=True,
    )
    if not protect_mid_window:
        assert joint_gain > fixed_gain + 0.001
        assert proposed[0].p_mw[1] < command.p_mw[1]
    state = initial
    box = point_box(initial)
    for k, row in enumerate(proposed, 1):
        box = certify_device_transition(devices, box, row).endpoint
        advanced = propagate_device_command(devices, state, row)
        assert isinstance(advanced, MultiDeviceState)
        state = advanced
        if protect_mid_window and k == 2:
            assert abs(state.storage_energy_mwh["pcs"] - protected) <= 1.01e-7
    assert matches_reference_state(state, reference[-1])


def test_fast_renewable_correction_obeys_the_shorter_response_and_firm_command_cap() -> (
    None
):
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    wind = base.devices.resources[0].model_copy(update={"alpha_p": 0.5})
    model = base.devices.model_copy(update={"resources": (wind,)})
    initial = MultiDeviceState(p_mw=(0.4,), q_mvar=(0,), storage_energy_mwh={})
    reference = sample_device_path(
        model, initial, TubeCommand(p_mw=(0.4,), q_mvar=(0,))
    )
    assert isinstance(reference, MultiDevicePathTrace)
    available = ((0.65,),) * 56
    load = ((0.0, 1.0),) * 56
    result = select_renewable_correction(
        base.network,
        model,
        reference,
        available,
        load,
        observe_second=5,
        peak_second=30,
        receiving_margin_mw=0.1,
        use_firm_command_limit=True,
    )
    assert result is not None
    gain = 0.98 * (1 - 0.5 ** (25 / 60)) * 0.25
    assert isclose(result.peak_addition_mw[0], gain, abs_tol=1e-12)
    assert result.rise_command.p_mw[0] < 0.65
    assert result.return_command.p_mw[0] < 0.4
    assert isclose(result.left_sample_energy_mwh, gain * 27.5 / 3600, abs_tol=1e-12)


@pytest.mark.parametrize("availability_dip", [0.65, 0.45])
def test_segmented_renewable_gain_respects_interior_availability(
    availability_dip: float,
) -> None:
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    wind = base.devices.resources[0].model_copy(
        update={"alpha_p": 1.0, "ramp_p_mw": 1.5}
    )
    model = base.devices.model_copy(update={"resources": (wind,)})
    initial = MultiDeviceState(p_mw=(0.4,), q_mvar=(0,), storage_energy_mwh={})
    reference = sample_device_path(
        model, initial, TubeCommand(p_mw=(0.4,), q_mvar=(0,))
    )
    assert isinstance(reference, MultiDevicePathTrace)
    available = tuple(
        (availability_dip if second == 30 else 0.65,) for second in range(5, 61)
    )
    result = select_segmented_renewable_correction(
        base.network,
        model,
        reference,
        available,
        ((0.0, 1.0),) * 56,
        seconds=(5, 15, 45, 60),
        receiving_margin_mw=0.4,
        use_firm_command_limit=False,
    )
    assert result is not None
    samples = result.sample_additions()
    assert samples[5] == samples[60] == (0.0,)
    if availability_dip == 0.65:
        assert samples[15] == pytest.approx((0.1998,))
        assert samples[45] == pytest.approx((0.1998,))
        assert result.left_sample_energy_mwh == pytest.approx(0.1998 * 42.5 / 3600)
    else:
        assert samples[30] == pytest.approx((0.04995,), abs=1e-6)
    assert result.left_sample_energy_mwh == pytest.approx(
        sum(r[0] for r in samples[:-1]) / 3600
    )


def test_segmented_redispatch_can_give_up_power_at_a_dip_for_more_net_energy() -> None:
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    wind = base.devices.resources[0].model_copy(
        update={"alpha_p": 1.0, "ramp_p_mw": 1.5}
    )
    model = base.devices.model_copy(update={"resources": (wind,)})
    initial = MultiDeviceState(p_mw=(0.4,), q_mvar=(0,), storage_energy_mwh={})
    reference = sample_device_path(
        model, initial, TubeCommand(p_mw=(0.4,), q_mvar=(0,))
    )
    assert isinstance(reference, MultiDevicePathTrace)
    available = tuple((0.4 if second == 30 else 0.65,) for second in range(5, 61))
    load = ((0.0, 1.0),) * 56
    assert (
        select_segmented_renewable_correction(
            base.network,
            model,
            reference,
            available,
            load,
            seconds=(5, 15, 40, 60),
            receiving_margin_mw=0.3,
            use_firm_command_limit=False,
        )
        is None
    )
    result = select_segmented_renewable_correction(
        base.network,
        model,
        reference,
        available,
        load,
        seconds=(5, 15, 40, 60),
        receiving_margin_mw=0.3,
        use_firm_command_limit=False,
        allow_redistribution=True,
    )
    assert result is not None
    samples = result.sample_additions()
    assert samples[15][0] > 0.1
    assert samples[30][0] <= 1e-12
    assert samples[40][0] < 0
    assert result.left_sample_energy_mwh > 0


def test_segmented_return_can_carry_output_across_a_minute_boundary() -> None:
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    wind = base.devices.resources[0].model_copy(
        update={"alpha_p": 1.0, "ramp_p_mw": 1.5}
    )
    model = base.devices.model_copy(update={"resources": (wind,)})
    state = MultiDeviceState(p_mw=(0.4,), q_mvar=(0,), storage_energy_mwh={})
    result = select_segmented_renewable_correction(
        base.network,
        model,
        (state,) * 121,
        ((0.65,),) * 116,
        ((0.0, 1.0),) * 116,
        seconds=(5, 15, 60, 105, 120),
        receiving_margin_mw=0.4,
        use_firm_command_limit=True,
    )
    assert result is not None
    sampled = result.sample_additions()
    assert len(sampled) == 121
    assert sampled[5] == sampled[120] == (0.0,)
    assert sampled[60] == pytest.approx((0.1998,))
    assert result.left_sample_energy_mwh == pytest.approx(0.1998 * 102.5 / 3600)


def test_forecast_loss_caps_keep_passive_downstream_load_in_the_loss_floor() -> None:
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    wind = base.devices.resources[0]
    inactive = wind.model_copy(update={"resource_id": "blocked-wind", "bus": "2"})
    model = base.devices.model_copy(update={"resources": (wind, inactive)})
    branch = base.network.branches[0]
    radial = base.network.model_copy(
        update={
            "buses": ("0", "1", "2"),
            "branches": (branch, branch.model_copy(update={"parent": 1, "child": 2})),
            "shunt_q_mvar": (0, 0, 0),
        }
    )
    state = MultiDeviceState(p_mw=(0.4, 0), q_mvar=(0, 0), storage_energy_mwh={})

    def solve(loss_cap_limit: LossCapLimit) -> SegmentedRenewableCorrection | None:
        return select_segmented_renewable_correction(
            radial,
            model,
            (state,) * 61,
            ((0.68, 0),) * 56,
            ((0, 0, 0.55),) * 56,
            seconds=(5, 30, 60),
            receiving_margin_mw=0.1,
            use_firm_command_limit=False,
            load_q_lower_mvar=((0, 0, 0),) * 56,
            loss_cap_limit=loss_cap_limit,
        )

    rated = solve("rating")
    forecast = solve("forecast")
    assert rated is not None and forecast is not None and forecast.axes == (0,)
    assert forecast.left_sample_energy_mwh > rated.left_sample_energy_mwh

    def point(value: float) -> PowerInterval:
        return PowerInterval(low=value, high=value)

    samples = forecast.sample_additions()
    p = tuple((point(0), point(-0.4 - delta[0]), point(0.55)) for delta in samples)
    q = ((point(0),) * 3,) * len(p)
    proof = certify_sampled_ac_window(radial, p, q)
    assert proof.certified
    assert (
        receiving_active_lower_bounds(
            radial, p[30], p[30], proof.branch_current_pu_bounds
        )[0]
        > 0.1
    )


@pytest.mark.parametrize("opening_second", (0, 1))
def test_verified_renewable_day_rejects_changed_boundaries_and_incomplete_spans(
    tmp_path: Path,
    opening_second: int,
) -> None:
    base = {
        "plan_sha256": "plan",
        "case_sha256": "case",
        "request_sha256": "request",
        "pre_observation_plan": opening_second == 0,
        "knots_seconds": [opening_second, 30, 60],
    }
    command = {"p_mw": [0.4], "q_mvar": [0]}
    correction = {
        "resource_ids": ["wind"],
        "seconds": [opening_second, 30, 60],
        "additions_at_knots_mw": [[0], [0.1], [0]],
        "commands": [command, command],
    }
    minute = {
        "certified_intervals": 60,
        "point_purchase_reduction_mwh": 0.001,
        "receiving_lower_mw": {"0": 0.1},
        "correction": correction,
    }
    left, right = tmp_path / "left.json", tmp_path / "right.json"
    options = {
        "plan_sha256": "plan",
        "case_sha256": "case",
        "request_sha256": "request",
    }
    left.write_text(
        json.dumps({**base, "verified": [{**minute, "minute": 0}]}), encoding="utf-8"
    )
    right.write_text(
        json.dumps({**base, "verified": [{**minute, "minute": 1}]}), encoding="utf-8"
    )
    result = load_verified_renewable_day((right, left), count=2, **options)
    assert [row.minute for row in result.packets] == [0, 1]
    assert result.receiving_lower_mw == {"0": 0.1}
    with pytest.raises(ValueError, match="cover the entire day"):
        load_verified_renewable_day((left,), count=2, **options)
    wrong_clock = {**correction, "seconds": [opening_second, 31, 60]}
    right.write_text(
        json.dumps(
            {**base, "verified": [{**minute, "minute": 1, "correction": wrong_clock}]}
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="declared correction clock"):
        load_verified_renewable_day((left, right), count=2, **options)
    right.write_text(
        json.dumps(
            {
                **base,
                "loss_cap_limit": "forecast",
                "verified": [{**minute, "minute": 1}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="same case, retained plan and controls"):
        load_verified_renewable_day((left, right), count=2, **options)
    wrong_amount = {
        **minute,
        "minute": 1,
        "reference_purchase_mwh": 0.004,
        "corrected_purchase_mwh": 0.002,
    }
    right.write_text(json.dumps({**base, "verified": [wrong_amount]}), encoding="utf-8")
    with pytest.raises(ValueError, match="purchase totals do not reconcile"):
        load_verified_renewable_day((left, right), count=2, **options)
    changed = {**correction, "additions_at_knots_mw": [[0], [0.1], [0.01]]}
    right.write_text(
        json.dumps(
            {**base, "verified": [{**minute, "minute": 1, "correction": changed}]}
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="restore its terminal state"):
        load_verified_renewable_day((left, right), count=2, **options)


def test_archived_two_minute_points_keep_the_shared_state_and_restore_the_reference(
    tmp_path: Path,
) -> None:
    domain = _joint_active_feeder_domain()
    model = domain.devices
    assert isinstance(model, MultiDeviceModel)
    state = MultiDeviceState(p_mw=(0.4,), q_mvar=(0.0,), storage_energy_mwh={})
    trace = sample_device_path(model, state, TubeCommand(p_mw=(0.4,), q_mvar=(0.0,)))
    assert isinstance(trace, MultiDevicePathTrace)
    forcing = ExternalCycle(
        start_second=0,
        bus_ids=("0", "1"),
        resource_ids=("wt",),
        policy=SecondInputPolicy(),
        source="captured_profile_with_native_variation",
        source_sha256="fixture",
        samples=(
            ExternalSample(
                load_p_mw=(0.0, 1.0), load_q_mvar=(0.0, 0.0), available_mw=(0.8,)
            ),
        )
        * 61,
    )
    correction = ArchivedRenewableCorrection(
        resource_ids=("wt",),
        seconds=(1, 60, 120),
        additions_at_knots_mw=((0.0,), (0.1,), (0.0,)),
        commands=(
            TubeCommand(p_mw=(0.5,), q_mvar=(0.0,)),
            TubeCommand(p_mw=(0.4,), q_mvar=(0.0,)),
        ),
    )
    saved = tmp_path / "pair.json"
    saved.write_text(
        json.dumps(
            {
                "plan_sha256": "plan",
                "case_sha256": "case",
                "packet_minutes": 2,
                "verified": [
                    {
                        "minute": 0,
                        "certified_intervals": 120,
                        "point_purchase_reduction_mwh": 0.001,
                        "receiving_lower_mw": {"0": 0.08},
                        "correction": correction.model_dump(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    archive = load_verified_renewable_day(
        (saved,), plan_sha256="plan", case_sha256="case", count=2
    )
    assert archive.packet_minutes == archive.minute_count == 2
    retained = archive.packets[0].correction
    first = apply_archived_renewable_path(model, trace, forcing, retained)
    second = apply_archived_renewable_path(
        model, trace, forcing, retained, offset_seconds=60
    )
    assert first.samples[-1].state == second.samples[0].state
    assert second.samples[0].state.p_mw == pytest.approx((0.5,))
    assert second.samples[-1].state == state
    assert retained is not None
    first_audit = audit_renewable_minute_commands(
        model, first, forcing, retained, 0, None
    )
    second_audit = audit_renewable_minute_commands(
        model, second, forcing, retained, 60, first_audit.endpoint
    )
    assert first_audit.seconds == 59
    assert second_audit.seconds == 60
    assert first_audit.endpoint == first.samples[-1].state
    assert second_audit.endpoint == state
    wrong_return = retained.model_copy(
        update={
            "commands": (retained.commands[0], TubeCommand(p_mw=(0.45,), q_mvar=(0.0,)))
        }
    )
    with pytest.raises(ValueError, match="do not reproduce the archived response"):
        audit_renewable_minute_commands(
            model, second, forcing, wrong_return, 60, first_audit.endpoint
        )
    schedule = RenewableHoldSchedule(
        resource_ids=retained.resource_ids, seconds=retained.seconds, commands=retained.commands,
    )
    observed = tuple(sample.available_mw for sample in forcing.samples)
    opening = replay_renewable_held_minute(model, trace, observed, schedule, 0, None)
    closing = replay_renewable_held_minute(
        model, trace, observed, schedule, 60, opening.samples[-1].state,
    )
    replay = RenewableHoldReplay(model)
    for _ in range(2):
        assert replay_renewable_held_minute(model, trace, observed, schedule, 0, None, replay=replay) == opening
        assert replay_renewable_held_minute(
            model, trace, observed, schedule, 60, opening.samples[-1].state, replay=replay,
        ) == closing
    assert opening.samples[-1].state == closing.samples[0].state
    assert closing.samples[-1].state == state
    for rebuilt, archived in ((opening, first), (closing, second)):
        assert tuple(item.state.p_mw[0] for item in rebuilt.samples) == pytest.approx(
            tuple(item.state.p_mw[0] for item in archived.samples), rel=0, abs=1e-15,
        )
    healthy = verify_renewable_held_network(model, domain.network, opening, forcing)
    assert healthy.certified
    assert len(healthy.intervals) == 60
    other_branch = domain.network.branches[0].model_copy(update={"child": 2})
    two_feeders = domain.network.model_copy(update={
        "buses": (*domain.network.buses, "2"),
        "branches": (*domain.network.branches, other_branch),
        "shunt_q_mvar": (0.0, 0.0, 0.0),
    })
    same_load = ExternalSample(
        load_p_mw=(0.0, 1.0, 1.0), load_q_mvar=(0.0, 0.0, 0.0), available_mw=(0.8,),
    )
    changed_load = forcing.model_copy(update={
        "bus_ids": two_feeders.buses,
        "samples": (same_load,) * 61,
        "closing_load": ExternalLoad(load_p_mw=(0.0, 0.4, 1.0), load_q_mvar=(0.0, 0.0, 0.0)),
    })
    reversal = verify_renewable_held_network(model, two_feeders, opening, changed_load)
    assert not reversal.certified
    assert reversal.closing_sample is not None and reversal.closing_sample.status == "certified"
    assert reversal.feeder_receiving_lower_mw[0] < 0 < reversal.feeder_receiving_lower_mw[1]
    baseline = meter_external_minute(domain.network, model, forcing, trace, 600, 0)
    corrected = meter_external_minute(domain.network, model, forcing, opening, 600, 0)
    assert corrected.purchased_mwh < baseline.purchased_mwh
    invalid_schedule = schedule.model_copy(update={"commands": wrong_return.commands})
    with pytest.raises(ValueError, match="restore the exact retained endpoint"):
        replay_renewable_held_minute(
            model, trace, observed, invalid_schedule, 60, opening.samples[-1].state,
        )
    with pytest.raises(ValueError, match="exceeds observed availability at second 60"):
        replay_renewable_held_minute(
            model, trace, (*observed[:-1], (0.49,)), schedule, 0, None, replay=replay,
        )


@pytest.mark.parametrize("opening_second", (0, 1))
def test_segmented_replan_preserves_executed_commands_and_terminal_power(
    opening_second: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    wind = base.devices.resources[0].model_copy(
        update={"alpha_p": 1.0, "ramp_p_mw": 1.5}
    )
    model = base.devices.model_copy(update={"resources": (wind,)})
    start = MultiDeviceState(p_mw=(0.4,), q_mvar=(0,), storage_energy_mwh={})
    sample_count = 61 - opening_second
    load = ((0.0, 1.0),) * sample_count
    seconds = (opening_second, 15, 32, 48, 60)
    first = select_segmented_renewable_correction(
        base.network,
        model,
        (start,) * 61,
        ((0.48,),) * sample_count,
        load,
        seconds=seconds,
        receiving_margin_mw=0.3,
        use_firm_command_limit=True,
    )
    assert first is not None
    presolve_calls: list[bool] = []
    if opening_second == 0:
        model_class = HighsLinearModel
        solve = model_class.solve

        def reject_presolve(self, *, time_limit_seconds, presolve=True):
            presolve_calls.append(presolve)
            if presolve:
                return OptimizeResult(
                    status=2, success=False, x=None, message="infeasible"
                )
            return solve(self, time_limit_seconds=time_limit_seconds, presolve=False)

        monkeypatch.setattr(model_class, "solve", reject_presolve)
    revised = select_segmented_renewable_correction(
        base.network,
        model,
        (start,) * 61,
        ((0.48,),) * (32 - opening_second) + ((0.65,),) * 29,
        load,
        seconds=seconds,
        receiving_margin_mw=0.3,
        use_firm_command_limit=True,
        replan_second=32,
        incumbent=first,
    )
    assert revised is not None
    if opening_second == 0:
        assert presolve_calls == [True, False]
    retained = first.sample_additions()
    sampled = revised.sample_additions()
    assert sampled[:33] == retained[:33]
    assert revised.commands[:2] == first.commands[:2]
    assert sampled[48][0] > retained[48][0] + 0.15
    assert sampled[-1] == retained[-1] == (0.0,)
    assert revised.left_sample_energy_mwh == pytest.approx(
        sum(row[0] for row in sampled[:-1]) / 3600
    )


def test_feeder_braking_allowance_starts_with_the_slowest_possible_allocation():
    model = _joint_active_feeder_domain().devices
    wind = model.resources[0]
    slow = wind.model_copy(update={"alpha_p": 0.1})
    fast = wind.model_copy(update={"resource_id": "pv", "alpha_p": 0.5})
    resources = (fast, slow)
    assert total_power_before_braking(resources, 0.45) == pytest.approx(0.5)
    assert total_power_before_braking(resources, 0.9) == pytest.approx(1.0)
    assert total_power_before_braking(resources, 1.15) == pytest.approx(1.5)
    assert total_power_before_braking(resources, 1.4) == pytest.approx(2.0)
    assert total_power_before_braking(resources, 1.41) == float("inf")


def test_feeder_braking_looks_ahead_to_the_next_load_envelope() -> None:
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    first = base.forecasts[0]
    forecasts = tuple(
        first.model_copy(
            update={
                "loads": (
                    first.loads[0],
                    first.loads[1].model_copy(
                        update={"p_mw": PowerInterval(low=low, high=high)}
                    ),
                )
            }
        )
        for low, high in ((0.9, 1.1), (0.3, 0.5))
    )
    device = base.devices.resources[0].model_copy(update={"alpha_p": 0.5})
    domain = base.model_copy(
        update={
            "devices": base.devices.model_copy(update={"resources": (device,)}),
            "forecasts": forecasts,
        }
    )
    initial = MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={})
    common = dict(
        storage_commands={}, roots=((0, 0.02),), maximum_drop_mw=0, device_braking=True
    )
    nominal = anticipated_incomer_floors(domain, initial, **common)
    robust = anticipated_incomer_floors(
        domain, initial, **common, include_load_uncertainty=True
    )
    assert [row[0][1] for row in nominal] == pytest.approx([0.22, 0.02])
    assert [row[0][1] for row in robust] == pytest.approx([0.42, 0.12])


def test_joint_active_feeder_distinguishes_both_sides_of_an_availability_drop():
    domain = _joint_active_feeder_domain()
    initial = MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={})
    common = dict(
        sample_seconds=1,
        storage_margin_mwh=0.0,
        receiving_margin_mw=0.0,
        solver_seconds=2.0,
    )
    planned = plan_joint_feeder_power(domain, initial, {}, **common)[0]
    clipped = plan_joint_feeder_power(
        domain, initial, {}, **common, allow_capability_drop_at_switch=True
    )[0]
    assert planned.purchase_mwh == pytest.approx((1 / 60, 1 / 60))
    assert clipped.purchase_mwh == pytest.approx(((1 - 59 / 120) / 60, 1 / 60))
    assert clipped.renewable_mw["wt"] == pytest.approx((0, 0))
    assert clipped.renewable_closing_mw["wt"] == (1, 0)
    assert clipped.maximum_capability_relaxation_mw == 0


def test_native_affine_limits_keep_interior_capacity_dips() -> None:
    assert affine_upper_limit_vertices((1.0, 1.1, 0.5, 0.8, 1.0)) == (
        (0, 1.0),
        (2, 0.5),
        (4, 1.0),
    )
    domain = _joint_active_feeder_domain()
    first = domain.forecasts[0]
    domain = domain.model_copy(update={"forecasts": (first, first)})
    initial = MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={})
    observed = ObservedActiveInputs(
        availability_mw=((1,), (1,), (1,)),
        load_mw={0: ((1, 1), (1, 1))},
        renewable_left_limits=((((0, 1), (1, 0.3)),), (((0, 1), (1, 1)),)),
        feeder_left_limits={0: (((0, 1), (1, 1)), ((0, 1), (1, 1)))},
        closing_load_mw={0: (1, 1)},
    )
    plan = plan_joint_feeder_power(
        domain,
        initial,
        {},
        sample_seconds=30,
        storage_margin_mwh=0,
        receiving_margin_mw=0,
        solver_seconds=2,
        observed=observed,
        allow_capability_drop_at_switch=True,
        exact_capability_clipping=True,
    )[0]
    opening = plan.renewable_mw["wt"]
    assert isclose(opening[0], 0.6, abs_tol=1e-9)
    assert isclose(opening[1], 1)
    assert isclose(plan.purchase_mwh[0], 0.85 / 60)
    assert isclose(plan.purchase_mwh[1], 0.3 / 60)


def test_native_grid_can_require_a_continuous_path_inside_held_periods() -> None:
    base = _joint_active_feeder_domain()
    domain = base.model_copy(update={"forecasts": (base.forecasts[0],) * 3})
    initial = MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={})
    observed = ObservedActiveInputs(
        availability_mw=((1,), (0.6,), (0.2,), (0.2,)),
        load_mw={0: ((1, 1),) * 3},
        renewable_left_limits=(
            (((0, 1), (1, 1)),),
            (((0, 0.6), (1, 1)),),
            (((0, 0.2), (1, 0.2)),),
        ),
        feeder_left_limits={0: (((0, 1), (1, 1)),) * 3},
        closing_load_mw={0: (1, 1, 1)},
    )
    plan = plan_joint_feeder_power(
        domain,
        initial,
        {},
        sample_seconds=30,
        storage_margin_mwh=0,
        receiving_margin_mw=0,
        solver_seconds=2,
        observed=observed,
        allow_capability_drop_at_switch=True,
        exact_capability_clipping=True,
        clip_only_at_held_boundary_minutes=2,
        terminal_active_mw={"wt": 0.1},
    )[0]
    assert plan.clipping_binary_count == 1
    assert plan.maximum_capability_relaxation_mw == 0
    assert plan.renewable_mw["wt"] == (0.6, 0.2, 0.1)
    assert plan.renewable_closing_mw["wt"] == (0.6, 1, 0.1)


def test_joint_feeder_bill_objective_shifts_purchase_using_frozen_prices() -> None:
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    pcs = base.devices.resources[0].model_copy(
        update={
            "resource_id": "pcs",
            "kind": "storage",
            "p": PowerInterval(low=-0.5, high=0.5),
        }
    )
    storage = TubeStorage(
        resource_id="pcs",
        energy_mwh=PowerInterval(low=0, high=1),
        eta_charge=1,
        eta_discharge=1,
    )
    prices = (280.0, 280.0, 1180.0, 1180.0)
    domain = base.model_copy(
        update={
            "devices": base.devices.model_copy(
                update={"resources": (pcs,), "storages": (storage,)}
            ),
            "forecasts": (base.forecasts[0].model_copy(update={"generation": ()}),) * 4,
            "economic_prices_cny_per_mwh": prices,
            "economic_rates": CostRates(0, 25, 0),
        }
    )
    initial = MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={"pcs": 0.5})
    common = dict(
        sample_seconds=1,
        storage_margin_mwh=0.0,
        receiving_margin_mw=0.0,
        solver_seconds=2.0,
    )
    base_plan = plan_joint_feeder_power(domain, initial, {"pcs": 0.5}, **common)[0]
    fee_plan = plan_joint_feeder_power(
        domain, initial, {"pcs": 0.5}, **common, minimize_bill=True
    )[0]
    assert sum(fee_plan.purchase_mwh[2:]) < sum(base_plan.purchase_mwh[2:])
    assert sum(p * e for p, e in zip(prices, fee_plan.purchase_mwh, strict=True)) < sum(
        p * e for p, e in zip(prices, base_plan.purchase_mwh, strict=True)
    )
    assert fee_plan.storage["pcs"].end_energy_mwh[-1] == pytest.approx(0.5)
    lossy_storage = storage.model_copy(update={"eta_charge": 0.85, "eta_discharge": 0.9})
    lossy_domain = domain.model_copy(update={
        "devices": domain.devices.model_copy(update={"storages": (lossy_storage,)}),
    })
    base_energy = sum(plan_joint_feeder_power(lossy_domain, initial, {"pcs": 0.5}, **common)[0].purchase_mwh)
    bill_energy = sum(plan_joint_feeder_power(lossy_domain, initial, {"pcs": 0.5}, **common, minimize_bill=True)[0].purchase_mwh)
    assert bill_energy > base_energy
    cap = (base_energy + bill_energy) / 2
    limited = plan_joint_feeder_power(
        lossy_domain,
        initial,
        {"pcs": 0.5},
        **common,
        minimize_bill=True,
        feeder_purchase_limits_mwh={0: cap},
    )[0]
    assert sum(limited.purchase_mwh) == pytest.approx(cap)
    assert limited.storage["pcs"].end_energy_mwh[-1] == pytest.approx(0.5)
    with pytest.raises(ValueError, match="existing feeder indices"):
        plan_joint_feeder_power(
            lossy_domain, initial, {"pcs": 0.5}, **common, feeder_purchase_limits_mwh={9: cap},
        )


def test_joint_feeder_keeps_fixed_storage_power_and_integrates_left_grid() -> None:
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    wind = base.devices.resources[0]
    battery = wind.model_copy(
        update={
            "resource_id": "pcs",
            "kind": "storage",
            "p": PowerInterval(low=-0.4, high=0.4),
            "ramp_p_mw": 0.8,
            "s_mva": 0.5,
        }
    )
    device_model = base.devices.model_copy(
        update={
            "resources": (wind, battery),
            "storages": (
                TubeStorage(
                    resource_id="pcs",
                    energy_mwh=PowerInterval(low=0, high=1),
                    eta_charge=1,
                    eta_discharge=1,
                ),
            ),
        }
    )
    forecasts = tuple(
        forecast.model_copy(
            update={
                "loads": (
                    forecast.loads[0],
                    forecast.loads[1].model_copy(
                        update={"p_mw": PowerInterval(low=2, high=2)}
                    ),
                ),
            }
        )
        for forecast in base.forecasts
    )
    commands = tuple(
        TubeCommand(p_mw=(0, power), q_mvar=(0, 0)) for power in (0.4, -0.4)
    )
    domain = base.model_copy(
        update={
            "devices": device_model,
            "forecasts": forecasts,
            "terminal_command": commands[-1],
        }
    )
    initial = MultiDeviceState(
        p_mw=(0, -0.4), q_mvar=(0, 0), storage_energy_mwh={"pcs": 0.5}
    )
    common = dict(
        sample_seconds=1,
        storage_margin_mwh=0.0,
        receiving_margin_mw=0.0,
        solver_seconds=2.0,
        fixed_storage_commands=commands,
        allow_capability_drop_at_switch=True,
    )

    row = plan_joint_feeder_power(domain, initial, {"pcs": 0.5}, **common)[0]
    assert row.storage == {}
    assert row.purchase_mwh == pytest.approx(
        ((2 - 59 / 120 + 0.4 / 60) / 60, (2 - 0.4 / 60) / 60)
    )
    with pytest.raises(ValueError, match="matched terminal energy"):
        plan_joint_feeder_power(domain, initial, {"pcs": 0.51}, **common)

    slower_battery = battery.model_copy(update={"alpha_p": 0.5})
    store = device_model.storages[0].model_copy(
        update={"eta_charge": 0.9, "eta_discharge": 0.8}
    )
    storage_model = device_model.model_copy(
        update={"resources": (slower_battery,), "storages": (store,)}
    )
    storage_opening = MultiDeviceState(
        p_mw=(-0.1,), q_mvar=(0,), storage_energy_mwh={"pcs": 0.5}
    )
    replayed = replay_active_endpoints(
        storage_model, storage_opening, {"pcs": (0.1, -0.1)}, {"pcs": 0.5}, 1
    )
    assert replayed["first_uncertified_minute"] is None
    assert replayed["maximum_prefix_endpoint_error_mw"] == pytest.approx(0)
    assert replayed["nominal_terminal_mwh"] == pytest.approx({"pcs": 0.5})


def test_joint_feeder_exact_clipping_cannot_invent_a_reduction_at_the_switch():
    base = _joint_active_feeder_domain()
    left, right = base.forecasts
    right = right.model_copy(
        update={
            "loads": (
                right.loads[0],
                right.loads[1].model_copy(
                    update={"p_mw": PowerInterval(low=0.3, high=0.3)}
                ),
            ),
            "generation": (FirmGeneration(resource_id="wt", minimum_available_mw=0.6),),
        }
    )
    domain = base.model_copy(update={"forecasts": (left, right)})
    state = MultiDeviceState(p_mw=(0,), q_mvar=(0,), storage_energy_mwh={})
    common = dict(
        sample_seconds=1,
        storage_margin_mwh=0.0,
        receiving_margin_mw=0.0,
        solver_seconds=2.0,
        allow_capability_drop_at_switch=True,
    )
    relaxed = plan_joint_feeder_power(domain, state, {}, **common)[0]
    exact = plan_joint_feeder_power(
        domain, state, {}, **common, exact_capability_clipping=True
    )[0]
    assert relaxed.maximum_capability_relaxation_mw == pytest.approx(0.2)
    assert exact.maximum_capability_relaxation_mw == pytest.approx(0)
    assert exact.purchase_mwh == pytest.approx(((1 - 0.3 * 59 / 120) / 60, 0))


def test_joint_feeder_ramp_sharing_preserves_the_original_technology_budget():
    base = _joint_active_feeder_domain()
    assert isinstance(base.devices, MultiDeviceModel)
    wind = base.devices.resources[0]
    controlled = wind.model_copy(update={"ramp_p_mw": 0.25})
    unavailable = wind.model_copy(update={"resource_id": "wt2", "ramp_p_mw": 0.5})
    devices = base.devices.model_copy(update={"resources": (controlled, unavailable)})
    forecast = base.forecasts[0].model_copy(
        update={
            "generation": (
                FirmGeneration(resource_id="wt", minimum_available_mw=1),
                FirmGeneration(resource_id="wt2", minimum_available_mw=0),
            ),
        }
    )
    domain = base.model_copy(
        update={
            "devices": devices,
            "forecasts": (forecast, forecast),
            "terminal_command": TubeCommand(p_mw=(0, 0), q_mvar=(0, 0)),
        }
    )
    initial = MultiDeviceState(p_mw=(0, 0), q_mvar=(0, 0), storage_energy_mwh={})
    parameters = dict(
        sample_seconds=1,
        storage_margin_mwh=0.0,
        receiving_margin_mw=0.0,
        solver_seconds=2.0,
    )
    assigned = plan_joint_feeder_power(domain, initial, {}, **parameters)[0]
    shared = plan_joint_feeder_power(
        domain, initial, {}, **parameters, aggregate_renewable_ramp=True
    )[0]
    assert assigned.renewable_mw["wt"] == pytest.approx((0.25, 0.5))
    assert shared.renewable_mw["wt"] == pytest.approx((0.75, 1))
    assert shared.renewable_mw["wt2"] == pytest.approx((0, 0))
    assert sum(shared.purchase_mwh) < sum(assigned.purchase_mwh)


def test_dual_bound_prices_negative_reduced_cost_at_the_upper_bound():
    bound = evaluate_dual_bound(
        csr_matrix([[1, 1]]),
        np.array([1]),
        np.array([1, 2]),
        [(0, 1), (0, 1)],
        np.array([1.3]),
    )
    assert bound == 1


def test_fixed_storage_branch_losses_accumulate_before_imports_are_clipped():
    base = network()
    branch = base.branches[0]
    tree = base.model_copy(
        update={
            "buses": ("0", "1", "2", "3"),
            "branches": (
                branch,
                branch.model_copy(update={"parent": 1, "child": 2}),
                branch.model_copy(update={"child": 3}),
            ),
            "shunt_q_mvar": (0, 0, 0, 0),
        }
    )
    net = np.array([[0.0, 0.5, 1.0, -0.25]])
    original = net.copy()
    lossless = native_purchase_floor(tree, net, (0, 2), include_losses=False)
    physical = native_purchase_floor(tree, net, (0, 2), include_losses=True)
    coefficient = branch.r_pu / (tree.base_mva * tree.voltage_max_pu**2)
    sending_inner = 1 + coefficient
    head = 0.5 + sending_inner
    assert lossless[0] == pytest.approx((1.5, 0), abs=1e-13)
    assert physical[0] == pytest.approx((head + coefficient * head**2, 0), abs=1e-13)
    assert np.array_equal(net, original)


def test_lossless_screen_matches_two_interval_energy_and_tariff_arithmetic():
    profile = SingleFleetProfile.model_validate(
        {
            "start": "2025-09-01T00:00:00+08:00",
            "network": {},
            "p_load_mw": ((1,), (1,)),
            "q_load_mvar": ((0,), (0,)),
            "purchase_price": (100, 200),
            "min_voltage_pu": 0.95,
            "max_voltage_pu": 1.05,
            "pcc_max_mw": 2,
            "min_power_factor": 0.9,
            "storage_throughput_cny_per_mwh": 10,
            "pv": ({"id": "pv", "bus": "b", "available_mw": (2, 0)},),
            "storage": (
                {
                    "id": "pcs",
                    "bus": "b",
                    "power_mw": 1,
                    "initial_mwh": 0.25,
                    "minimum_mwh": 0,
                    "capacity_mwh": 1,
                    "eta_charge": 0.8,
                    "eta_discharge": 0.9,
                },
            ),
        }
    )
    settings = {"load_fraction": 0, "renewable_fraction": 0, "sample_seconds": 1}
    matched = {"pcs": 0.25}
    # Charge 0.25 MWh from PV. The battery later supplies 0.18 MWh at the
    # same terminal inventory; grid supplies the remaining 0.07 MWh.
    assert solve_relaxation(
        profile,
        **settings,
        terminal_mwh=matched,
        minimize_cost=False,
    ) == pytest.approx(0.07, abs=1e-9)
    schedules: dict[str, SlotStorageSchedule] = {}
    bound = solve_slot_relaxation(
        profile,
        np.array([1.0, 1.0]),
        np.array([2.0, 0.0]),
        sample_seconds=1,
        terminal_mwh=matched,
        minimize_cost=False,
        relax_storage_sampling=False,
        record_storage=schedules.update,
    )
    assert bound == pytest.approx(0.07, abs=1e-9)
    assert schedules["pcs"].charge_mw == pytest.approx((1.0, 0.0))
    assert schedules["pcs"].discharge_mw == pytest.approx((0.0, 0.72))
    assert schedules["pcs"].end_energy_mwh == pytest.approx((0.45, 0.25))
    smoothed_bound = solve_slot_relaxation(
        profile,
        np.array([1.0, 1.0]),
        np.array([2.0, 0.0]),
        sample_seconds=1,
        terminal_mwh=matched,
        minimize_cost=False,
        relax_storage_sampling=False,
        record_storage=schedules.update,
        candidate_movement_purchase_allowance_mwh=0.04,
    )
    assert smoothed_bound == pytest.approx(bound, abs=1e-9)
    assert schedules["pcs"].charge_mw == pytest.approx((0.56 / (0.8 * 0.9), 0.0))
    assert schedules["pcs"].discharge_mw == pytest.approx((0.0, 0.56))
    assert schedules["pcs"].end_energy_mwh[-1] == pytest.approx(0.25)
    five_minute_cost = solve_slot_relaxation(
        profile,
        np.ones(6),
        np.array([2.0, 2.0, 2.0, 0.0, 0.0, 0.0]),
        sample_seconds=1,
        slot_minutes=5,
        terminal_mwh=matched,
        minimize_cost=True,
        relax_storage_sampling=False,
        record_storage=schedules.update,
    )
    assert five_minute_cost == pytest.approx(0.07 * 200 + (0.25 + 0.18) * 10, abs=1e-8)
    assert schedules["pcs"].end_energy_mwh[2] == pytest.approx(0.45)
    assert schedules["pcs"].end_energy_mwh[-1] == pytest.approx(0.25)
    assert solve_relaxation(
        profile,
        **settings,
        terminal_mwh=matched,
        minimize_cost=True,
    ) == pytest.approx(0.07 * 200 + (0.25 + 0.18) * 10, abs=1e-8)
    assert solve_relaxation(
        profile,
        **settings,
        terminal_mwh=None,
        minimize_cost=False,
    ) == pytest.approx(0, abs=1e-9)
    # With a 1 MW rating, the signed left-meter allowance is 1/3600 MWh
    # per slot. There are 30 potentially varying minutes for throughput.
    assert solve_relaxation(
        profile,
        **settings,
        terminal_mwh=matched,
        minimize_cost=True,
        relax_storage_sampling=True,
    ) == pytest.approx(
        (0.07 - 1 / 3600) * 200 + (0.25 + 0.18 - 30 / 3600) * 10, abs=1e-8
    )


def test_linear_curve_uses_left_sample_clock_for_purchase_meter():
    profile = SingleFleetProfile.model_validate(
        {
            "start": "2025-09-01T00:00:00+08:00",
            "network": {},
            "forecast_interpolation": "linear",
            "p_load_mw": ((0,), (2,)),
            "q_load_mvar": ((0,), (0,)),
            "purchase_price": (100, 200),
            "min_voltage_pu": 0.95,
            "max_voltage_pu": 1.05,
            "pcc_max_mw": 2,
            "min_power_factor": 0.9,
            "storage_throughput_cny_per_mwh": 0,
        }
    )
    # At 5-minute steps the first interval averages 0, 2/3, and 4/3 MW.
    assert solve_relaxation(
        profile,
        load_fraction=0,
        renewable_fraction=0,
        sample_seconds=300,
        terminal_mwh={},
        minimize_cost=True,
    ) == pytest.approx((2 / 3) * 0.25 * 100 + 2 * 0.25 * 200, abs=1e-8)
