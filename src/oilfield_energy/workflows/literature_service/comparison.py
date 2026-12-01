"""Causal same-target P versus directional DLR execution on the shared physical object."""

from hashlib import sha256
from oilfield_energy.modules.dispatch.api import (
    directional_packet,
    directional_dispatch,
)
from oilfield_energy.modules.dispatch.contracts import DLRStorage, DirectionalPacket
from oilfield_energy.modules.resources.contracts import TubeCommand, TubeState
from oilfield_energy.workflows.baseline_study.api import (
    LibraryController,
    advance_physical_object,
    emergency_commands,
    validate_observations,
)
from oilfield_energy.workflows.baseline_study.contracts import (
    StudyInput,
    Frame,
    CandidateProposal,
    Selection,
    Commands,
    TrialPath,
)
from .contracts_comparison import L1Request, L1Run, L1Step, L1Comparison, L1Method
from .projection import project_reference, pcc_power
from .targets import storage_axis, recovery_reference
from .target_path import InitialEnergyPath


def finite_minimum(
    costs: tuple[float, ...], allowed: tuple[bool, ...], seconds: float
) -> Selection:
    indices = [i for i, ok in enumerate(allowed) if ok]
    if seconds <= 0 or not indices:
        return Selection(index=None, status="no certified target-return candidate")
    i = min(indices, key=lambda j: costs[j])
    return Selection(
        index=i, status="finite minimum", lower_bound=costs[i], upper_bound=costs[i]
    )


def run_l1_method(study: StudyInput, request: L1Request, method: L1Method) -> L1Run:
    return execute_l1(study, request, method)


def execute_l1(
    study: StudyInput,
    request: L1Request,
    method: L1Method,
    recorded: L1Run | None = None,
) -> L1Run:
    if (
        study.tasks
        or study.service_requests
        or study.faults
        or study.forecast_releases
        or study.settings.profile != "full"
    ):
        raise ValueError(
            "L1 requires a dedicated full-check input without unrelated obligations"
        )
    if method not in ("DLR-AC-directional-v1", "P-L1-common-target-v1"):
        raise ValueError("unsupported L1 method")
    settings = request.search
    if study.settings.decision_budget_seconds != settings.projection_budget_seconds:
        raise ValueError("both methods must share the declared total decision budget")
    call_minutes = len(settings.discharge_requests_mw)
    if len(study.observations) != call_minutes + settings.recovery_minutes:
        raise ValueError(
            "L1 input must cover the complete call and original recovery deadline"
        )
    validate_observations(study)
    axes = tuple(storage_axis(r.devices) for r in study.domain.regions)
    states = tuple(r.initial for r in study.domain.regions)
    if any(s.p_mw[i] != 0 for s, i in zip(states, axes, strict=True)):
        raise ValueError("L1 storage must start stopped")
    devices = tuple(
        DLRStorage(
            device_id=r.region + ":" + r.devices.resources[i].resource_id,
            initial_mwh=s.energy_mwh,
            minimum_mwh=r.devices.energy_mwh.low,
            maximum_mwh=r.devices.energy_mwh.high,
            discharge_mw=r.devices.resources[i].p.high,
            charge_mw=-r.devices.resources[i].p.low,
            eta_charge=r.devices.eta_charge,
            eta_discharge=r.devices.eta_discharge,
        )
        for r, s, i in zip(study.domain.regions, states, axes, strict=True)
    )
    packet = directional_packet(devices, request.direction, settings.reserved_mwh)
    goals = tuple(s.energy_mwh for s in states)
    reverse = request.direction == "charge"
    sign = -1 if reverse else 1
    bounds = tuple(
        g + e * d.eta_charge if reverse else g - e / d.eta_discharge
        for g, e, d in zip(goals, packet.virtual_input_energy_mwh, devices, strict=True)
    )
    if method == "P-L1-common-target-v1":
        # DLR truncation is its own algorithmic inner set, not the common
        # physical domain imposed on P. P proves its own target-return path.
        bounds = tuple(d.maximum_mwh if reverse else d.minimum_mwh for d in devices)
    baseline = tuple(TubeCommand(p_mw=s.p_mw, q_mvar=s.q_mvar) for s in states)
    control_study = study.model_copy(update={"terminal": baseline, "prefixes": ((),)})
    candidate: CandidateProposal | None = None

    def provide(frame: Frame, seconds: float) -> CandidateProposal:
        if candidate is None:
            raise ValueError("current service candidate unavailable")
        return candidate

    controller = (
        LibraryController(
            control_study,
            "P-common",
            finite_minimum,
            provide,
            path_builder=InitialEnergyPath(request, baseline, goals),
        )
        if method == "P-L1-common-target-v1"
        else None
    )
    from .comparison_evidence import replay_initial, replay_projection, replay_decision

    initial_frame = Frame(
        minute=0, states=states, tasks=(), observed=study.observations[0]
    )
    if recorded is not None:
        if len(recorded.steps) != len(study.observations):
            raise ValueError("L1 replay step axis differs")
        replay_initial(study, request, recorded, initial_frame, baseline, goals)
        initialization = recorded.initialization_seconds
        if controller is not None:
            controller.retained = recorded.initial_path
    else:
        initialization = controller.initialize(initial_frame) if controller else 0.0
    initial_path = controller.retained if controller else None
    initialized = controller.retained is not None if controller else None
    records: list[L1Step] = []
    for minute, observed in enumerate(study.observations):
        frame = Frame(minute=minute, states=states, tasks=(), observed=observed)
        magnitude = (
            settings.discharge_requests_mw[minute] if minute < call_minutes else None
        )
        requested = sign * magnitude if magnitude is not None else None
        remaining = tuple(
            max(
                0.0,
                (bound - s.energy_mwh) / d.eta_charge
                if reverse
                else (s.energy_mwh - bound) * d.eta_discharge,
            )
            for bound, s, d in zip(bounds, states, devices, strict=True)
        )
        if controller is None:
            remaining = tuple(
                min(e, available)
                for e, available in zip(
                    packet.virtual_input_energy_mwh, remaining, strict=True
                )
            )
        reason = ""
        if requested is None:
            reference = recovery_reference(study, frame, goals, reverse=reverse)
        elif controller is None:
            capacity = sum(
                min(d.charge_mw if reverse else d.discharge_mw, e * 60)
                for d, e in zip(devices, remaining, strict=True)
            )
            if magnitude is not None and magnitude > capacity:
                reason = "requested magnitude exceeds remaining integrator reference capacity; original request retained"
            reference, _ = directional_dispatch(
                packet, remaining, min(abs(requested), capacity), 1 / 60
            )
        else:
            ratings = tuple(d.charge_mw if reverse else d.discharge_mw for d in devices)
            reference = tuple(requested * p / sum(ratings) for p in ratings)
        if recorded is None:
            attempts, selected, exhausted, elapsed = project_reference(
                study,
                frame,
                baseline,
                reference,
                settings,
                requested,
                bounds,
                goals,
                reverse=reverse,
                economic=controller is not None,
            )
        else:
            attempts, selected, exhausted, elapsed = replay_projection(
                study,
                frame,
                baseline,
                reference,
                settings,
                requested,
                bounds,
                goals,
                recorded.steps[minute],
                reverse=reverse,
                economic=controller is not None,
            )
        proposal = attempts[selected].command if selected is not None else None
        decision = None
        if controller:
            candidate = CandidateProposal(
                commands=proposal,
                source=request.p_candidate,
                reason=reason,
                frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
            )
            # Candidate construction belongs to the same total decision budget.
            controller.study = control_study.model_copy(
                update={
                    "settings": control_study.settings.model_copy(
                        update={
                            "decision_budget_seconds": max(
                                1e-6, study.settings.decision_budget_seconds - elapsed
                            )
                        }
                    )
                }
            )
            if recorded is None:
                decision = controller.decide(
                    frame,
                    planning_available=elapsed < study.settings.decision_budget_seconds,
                )
                decision = decision.model_copy(
                    update={"elapsed_seconds": decision.elapsed_seconds + elapsed}
                )
            else:
                decision = replay_decision(
                    study,
                    request,
                    frame,
                    baseline,
                    goals,
                    controller.retained,
                    candidate,
                    recorded.steps[minute],
                )
                if decision.source == "economic":
                    controller.retained = decision.path
            command = decision.command or emergency_commands(study, frame)
        else:
            command = proposal or emergency_commands(study, frame)
        physical = advance_physical_object(study, frame, command)
        base_states = tuple(
            TubeState(p_mw=u.p_mw, q_mvar=u.q_mvar, energy_mwh=s.energy_mwh)
            for u, s in zip(baseline, states, strict=True)
        )
        base = pcc_power(study, frame, base_states)
        delivered = tuple(
            base - sum(n.pcc_p_mw for n in sample.networks if n is not None)
            if base is not None and all(n is not None for n in sample.networks)
            else None
            for sample in physical.samples
        )
        endpoint = (
            abs(delivered[-1] - requested)
            if requested is not None and delivered[-1] is not None
            else None
        )
        maximum = (
            max(abs(p - requested) for p in delivered if p is not None)
            if requested is not None and all(p is not None for p in delivered)
            else None
        )
        energy_error = tuple(
            s.energy_mwh - g for s, g in zip(physical.after, goals, strict=True)
        )
        returned = (
            requested is None
            and all(abs(e) <= settings.return_tolerance_mwh for e in energy_error)
            and all(
                abs(s.p_mw[i]) <= settings.stopped_tolerance_mw
                for s, i in zip(physical.after, axes, strict=True)
            )
        )
        records.append(
            L1Step(
                minute=minute,
                requested_mw=requested,
                reference_storage_mw=reference,
                reference_energy_available_mwh=remaining,
                reference_reason=reason,
                attempts=attempts,
                selected_index=selected,
                candidate_exhausted=exhausted,
                candidate_seconds=elapsed,
                decision=decision,
                command=command,
                physical=physical,
                delivered_mw=delivered,
                endpoint_error_mw=endpoint,
                maximum_sampled_error_mw=maximum,
                delivered_energy_mwh=sum(
                    (a + b) / 2 * study.settings.sampling_seconds / 3600
                    for a, b in zip(delivered, delivered[1:])
                    if a is not None and b is not None
                )
                if all(p is not None for p in delivered)
                else None,
                energy_error_mwh=energy_error,
                returned=returned,
            )
        )
        states = physical.after
    return summarize_run(
        study,
        request,
        method,
        packet,
        goals,
        baseline,
        initialized,
        initial_path,
        initialization,
        tuple(records),
    )


def summarize_run(
    study: StudyInput,
    request: L1Request,
    method: L1Method,
    packet: DirectionalPacket,
    goals: tuple[float, ...],
    baseline: Commands,
    initialized: bool | None,
    initial_path: TrialPath | None,
    initialization: float,
    rows: tuple[L1Step, ...],
) -> L1Run:
    # Serialization authority below validates the explicitly assembled model.
    call = tuple(r for r in rows if r.requested_mw is not None)
    endpoint = all(
        r.endpoint_error_mw is not None
        and r.endpoint_error_mw <= request.search.tracking_tolerance_mw
        for r in call
    )
    sampled = all(
        r.maximum_sampled_error_mw is not None
        and r.maximum_sampled_error_mw <= request.search.tracking_tolerance_mw
        for r in call
    )
    physical = all(r.physical.physical_verdict == "passed" for r in rows)
    known = sum(
        (r.physical.purchase_cny or 0)
        + r.physical.throughput_cny
        + r.physical.curtailment_cny
        for r in rows
    )
    missing = sum(r.physical.purchase_cny is None for r in rows)
    axes = tuple(storage_axis(r.devices) for r in study.domain.regions)
    corrections = sum(
        any(
            abs(s.p_mw[i] - p) > request.search.tracking_tolerance_mw
            for s, i, p in zip(
                r.physical.after, axes, r.reference_storage_mw, strict=True
            )
        )
        for r in call
    )
    loss = None
    if all(r.delivered_energy_mwh is not None for r in rows):
        storage = sum(
            sum(
                (a.states[j].p_mw[i] + b.states[j].p_mw[i]) / 2
                for j, i in enumerate(axes)
            )
            * study.settings.sampling_seconds
            / 3600
            for r in rows
            for a, b in zip(r.physical.samples, r.physical.samples[1:])
        )
        loss = (
            sum(
                r.delivered_energy_mwh
                for r in rows
                if r.delivered_energy_mwh is not None
            )
            - storage
        )
    return L1Run.model_validate(
        dict(
            method=method,
            input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
            request=request,
            packet=packet,
            reference_energy_scope="DLR_virtual_truncation"
            if method == "DLR-AC-directional-v1"
            else "physical_bounds_and_P_return_certificate",
            target_energy_mwh=goals,
            baseline_commands=baseline,
            initial_path_established=initialized,
            initial_path=initial_path,
            initialization_seconds=initialization,
            steps=rows,
            endpoint_tracking=endpoint,
            sampled_tracking=sampled,
            physical_certified=physical,
            returned_at_deadline=rows[-1].returned,
            first_return_minute=next((r.minute + 1 for r in rows if r.returned), None),
            complete_bill_cny=None if missing else known,
            known_bill_cny=known,
            missing_bill_minutes=missing,
            maximum_endpoint_error_mw=max(
                (r.endpoint_error_mw for r in call if r.endpoint_error_mw is not None),
                default=None,
            ),
            maximum_sampled_error_mw=max(
                (
                    r.maximum_sampled_error_mw
                    for r in call
                    if r.maximum_sampled_error_mw is not None
                ),
                default=None,
            ),
            storage_correction_fraction=corrections / len(call),
            pcc_minus_storage_energy_mwh=loss,
            endpoint_physical_return_success=endpoint
            and physical
            and rows[-1].returned,
        )
    )


def compare_l1(study: StudyInput, request: L1Request) -> L1Comparison:
    dlr = run_l1_method(study, request, "DLR-AC-directional-v1")
    p = run_l1_method(study, request, "P-L1-common-target-v1")
    return summarize_comparison(study, request, dlr, p)


def summarize_comparison(
    study: StudyInput, request: L1Request, dlr: L1Run, p: L1Run
) -> L1Comparison:
    both = dlr.endpoint_physical_return_success and p.endpoint_physical_return_success
    difference = (
        p.complete_bill_cny - dlr.complete_bill_cny
        if p.complete_bill_cny is not None and dlr.complete_bill_cny is not None
        else None
    )
    return L1Comparison(
        input_sha256=dlr.input_sha256,
        request=request,
        runs=(dlr, p),
        both_successful=both,
        complete_cost_difference_p_minus_dlr_cny=difference,
        common_success_cost_difference_p_minus_dlr_cny=difference if both else None,
    )


def replay_l1(study: StudyInput, comparison: L1Comparison) -> int:
    for result in comparison.runs:
        replayed = execute_l1(study, comparison.request, result.method, recorded=result)
        if replayed != result:
            raise ValueError(
                "L1 reference, physical execution, accounting or summary differs"
            )
    if (
        tuple(r.method for r in comparison.runs)
        != ("DLR-AC-directional-v1", "P-L1-common-target-v1")
        or summarize_comparison(study, comparison.request, *comparison.runs)
        != comparison
    ):
        raise ValueError("L1 comparison identity or paired summary differs")
    return sum(len(r.steps) for r in comparison.runs)
