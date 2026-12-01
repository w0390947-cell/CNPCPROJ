# pyright: strict
"""DLR reference plus explicit AC adapter on the common physical object."""

from hashlib import sha256
from collections.abc import Callable
from oilfield_energy.modules.dispatch.api import dlr_dispatch, dlr_packet
from oilfield_energy.modules.dispatch.contracts import DLRDevice
from oilfield_energy.modules.resources.contracts import TubeCommand, TubeState
from oilfield_energy.workflows.baseline_study.api import (
    advance_physical_object,
    emergency_commands,
    validate_observations,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    Commands,
    Frame,
    StudyInput,
)
from .contracts import DLRACRequest, DLRACResult, DLRACStep, ProjectionAttempt
from .projection import pcc_power, project_reference
from .targets import recovery_reference, storage_axis


def run_dlr_ac(study: StudyInput, request: DLRACRequest) -> DLRACResult:
    """Quality-mode finite adaptation, with all failures and recovery minutes retained."""
    return execute_dlr_ac(study, request, project_reference)


Projection = Callable[
    [
        StudyInput,
        Frame,
        Commands,
        tuple[float, ...],
        DLRACRequest,
        float | None,
        tuple[float, ...],
        tuple[float, ...],
    ],
    tuple[tuple[ProjectionAttempt, ...], int | None, bool, float],
]


def execute_dlr_ac(
    study: StudyInput, request: DLRACRequest, project: Projection
) -> DLRACResult:
    """Shared execution/accounting for live candidate search and saved-prefix replay."""
    if study.tasks or study.service_requests or study.faults or study.forecast_releases:
        raise ValueError(
            "L1 requires a dedicated input without P deadline/service/fault/release events"
        )
    if (
        len(study.observations)
        != len(request.discharge_requests_mw) + request.recovery_minutes
    ):
        raise ValueError(
            "observations must exactly cover the call and declared recovery horizon"
        )
    validate_observations(study)
    regions = study.domain.regions
    axes = tuple(storage_axis(r.devices) for r in regions)
    states = tuple(r.initial for r in regions)
    if any(s.p_mw[i] != 0 for s, i in zip(states, axes, strict=True)):
        raise ValueError("L1 call must begin with stopped storage")
    devices = tuple(
        DLRDevice(
            device_id=r.region + ":" + r.devices.resources[i].resource_id,
            discharge_mw=r.devices.resources[i].p.high,
            charge_mw=-r.devices.resources[i].p.low,
            extractable_mwh=(s.energy_mwh - r.devices.energy_mwh.low)
            * r.devices.eta_discharge,
            round_trip_efficiency=r.devices.eta_charge * r.devices.eta_discharge,
        )
        for r, s, i in zip(regions, states, axes, strict=True)
    )
    packet = dlr_packet(devices, request.reserved_mwh)
    goals = tuple(s.energy_mwh for s in states)
    floors = tuple(
        goal - e / r.devices.eta_discharge
        for goal, e, r in zip(goals, packet.virtual_energy_mwh, regions, strict=True)
    )
    # Freeze all non-storage channels before the call. In particular SVG changes
    # in the adapter cannot redefine the counterfactual baseline or hide losses.
    baseline = tuple(TubeCommand(p_mw=s.p_mw, q_mvar=s.q_mvar) for s in states)
    steps: list[DLRACStep] = []
    first_return: int | None = None
    for minute, observed in enumerate(study.observations):
        frame = Frame(minute=minute, states=states, observed=observed, tasks=())
        requested = (
            request.discharge_requests_mw[minute]
            if minute < len(request.discharge_requests_mw)
            else None
        )
        remaining = tuple(
            max(0.0, min(e, (s.energy_mwh - floor) * r.devices.eta_discharge))
            for s, floor, r, e in zip(
                states, floors, regions, packet.virtual_energy_mwh, strict=True
            )
        )
        reference_reason = ""
        if requested is not None:
            # Only the currently released scalar request is passed to DLR.
            try:
                reference, _ = dlr_dispatch(devices, remaining, requested, 1 / 60)
            except ValueError as exc:
                reference_reason = str(exc)
                # De-rate only the reference to the current integrator capability;
                # continue measuring the original request, never replace it.
                capacity = sum(
                    min(d.discharge_mw, e * 60)
                    for d, e in zip(devices, remaining, strict=True)
                )
                reference, _ = dlr_dispatch(
                    devices, remaining, min(requested, capacity), 1 / 60
                )
        else:
            reference = recovery_reference(study, frame, goals)
        attempts, selected, exhausted, elapsed = project(
            study,
            frame,
            baseline,
            reference,
            request,
            requested,
            floors,
            goals,
        )
        command = (
            attempts[selected].command
            if selected is not None
            else emergency_commands(study, frame)
        )
        physical = advance_physical_object(study, frame, command)
        baseline_states = tuple(
            TubeState(p_mw=u.p_mw, q_mvar=u.q_mvar, energy_mwh=s.energy_mwh)
            for u, s in zip(baseline, states, strict=True)
        )
        baseline_pcc = pcc_power(study, frame, baseline_states)
        delivered = tuple(
            baseline_pcc - sum(n.pcc_p_mw for n in sample.networks if n is not None)
            if baseline_pcc is not None and all(n is not None for n in sample.networks)
            else None
            for sample in physical.samples
        )
        endpoint_error = (
            abs(delivered[-1] - requested)
            if requested is not None and delivered[-1] is not None
            else None
        )
        maximum_error = (
            max(abs(p - requested) for p in delivered if p is not None)
            if requested is not None and all(p is not None for p in delivered)
            else None
        )
        errors = tuple(
            s.energy_mwh - goal for s, goal in zip(physical.after, goals, strict=True)
        )
        returned = (
            requested is None
            and all(abs(e) <= request.return_tolerance_mwh for e in errors)
            and all(
                abs(s.p_mw[i]) <= request.stopped_tolerance_mw
                for s, i in zip(physical.after, axes, strict=True)
            )
        )
        if returned and first_return is None:
            first_return = minute + 1
        steps.append(
            DLRACStep(
                stage="discharge" if requested is not None else "recovery",
                requested_mw=requested,
                reference_storage_mw=reference,
                virtual_remaining_mwh=remaining,
                reference_reason=reference_reason,
                selected_index=selected,
                command=command,
                attempts=attempts,
                exhausted=exhausted,
                elapsed_seconds=elapsed,
                physical=physical,
                baseline_pcc_mw=baseline_pcc,
                delivered_mw=delivered,
                endpoint_tracking_error_mw=endpoint_error,
                maximum_sampled_tracking_error_mw=maximum_error,
                initial_energy_error_mwh=errors,
                returned=returned,
                storage_reference_correction_mw=tuple(
                    s.p_mw[i] - p
                    for s, i, p in zip(physical.after, axes, reference, strict=True)
                ),
                pcc_delivery_minus_storage_mw=(
                    delivered[-1]
                    - sum(s.p_mw[i] for s, i in zip(physical.after, axes, strict=True))
                )
                if delivered[-1] is not None
                else None,
                delivered_energy_mwh=sum(
                    (a + b) / 2 * study.settings.sampling_seconds / 3600
                    for a, b in zip(delivered, delivered[1:])
                    if a is not None and b is not None
                )
                if all(p is not None for p in delivered)
                else None,
            )
        )
        states = physical.after
    discharge = steps[: len(request.discharge_requests_mw)]
    return DLRACResult(
        request=request,
        input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
        packet=packet,
        baseline_commands=baseline,
        target_energy_mwh=goals,
        steps=tuple(steps),
        complete_endpoint_tracking=all(
            s.endpoint_tracking_error_mw is not None
            and s.endpoint_tracking_error_mw <= request.tracking_tolerance_mw
            for s in discharge
        ),
        complete_sampled_tracking=all(
            s.maximum_sampled_tracking_error_mw is not None
            and s.maximum_sampled_tracking_error_mw <= request.tracking_tolerance_mw
            for s in discharge
        ),
        returned_at_end=steps[-1].returned,
        first_return_minute=first_return,
        physical_certified=all(s.physical.physical_verdict == "passed" for s in steps),
    )
