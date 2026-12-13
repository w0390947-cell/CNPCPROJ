"""Commit each physical cycle against the retained continuation and replay its evidence."""

from collections.abc import Callable
from time import perf_counter
from typing import Literal

from oilfield_energy.modules.control.api import (
    approach_device_command,
)
from oilfield_energy.modules.resources.api import (
    point_box,
    tube_contains,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceState,
    MultiDeviceModel,
    MultiDeviceState,
    RenewableHoldSchedule,
    TubeCommand,
)
from oilfield_energy.modules.studies.api import (
    active_device_commands,
    command_receipts,
    simulate_execution_path,
)
from oilfield_energy.modules.studies.contracts import ExternalCycle

from .admission import admit_tracking_target
from .certificates import (
    ObservationOutsideForecast,
    certify_unified_plan,
    certify_unified_terminal,
    device_model_at,
    validate_unified_observation,
)
from .command_admission import admit_command
from .contracts_renewable_forecast import (
    RenewablePacketProposal,
    RenewableRevisionDecision,
    RenewableRevisionInput,
)
from .contracts_unified import (
    SingleForecastEnvelope,
    UnifiedDomain,
    UnifiedExecution,
    UnifiedPlanCertificate,
    UnifiedStep,
)
from .external_forecast import FAILURE_REASONS, forecast_excursions
from .planning import validate_pq_proposal
from .preparation import prepare_certified_cycle
from .renewable_packet_execution import (
    PreparedRenewablePacket,
    check_renewable_packet_forecast,
    execute_renewable_packet_minute,
    prepare_renewable_packet,
)
from .renewable_packet_feedback import revise_renewable_packet_minute
from .standby_tracking import standby_target
from .tasks import TaskCertificateUnavailable, assess_hard_task
from .tracking import certify_tracking_target, clear_tracking_cache


class UnifiedSingleController:
    """The sole authority for committing one device cycle and retaining its tail."""

    def __init__(
        self, domain: UnifiedDomain, initial: DeviceState, *, renewable_clock: Callable[[], float] = perf_counter,
    ) -> None:
        if domain.version not in ("unified-single-v8", "unified-single-v9"):
            raise ValueError("historical execution requires the archived model")
        self.failure = ""
        self.assumption_violated = False
        self.domain, self.state = domain, initial
        for r, p in zip(device_model_at(domain, 0).resources, initial.p_mw, strict=True):
            if domain.version == "unified-single-v9" and r.kind in ("wind", "pv") and p > r.p.high:
                raise ValueError(f"设备 {r.resource_id} 实际起点 {p:g} MW 超过首分钟可保证的可用功率 {r.p.high:g} MW，"
                                 "当前预测允许可用量立即下降，无法认证整分钟过渡。")
        self.terminal_proof_digest = "" if domain.finite_backup is not None else certify_unified_terminal(domain)
        try:
            initial_plan = certify_unified_plan(domain, point_box(initial), 0)
        except TaskCertificateUnavailable:
            initial_plan = certify_unified_plan(
                domain, point_box(initial), 0, require_task=False
            )
        self.plans = [initial_plan]
        self.task_required = initial_plan.task_continuation is not None
        self.steps: list[UnifiedStep] = []
        self._archived_steps = 0
        self._archived_plans = 0
        self.released_commands: set[str] = set()
        self.target: tuple[float, float] | None = None
        self.deadline: int = domain.response_steps
        self.expected = point_box(initial)
        self.feedback_disposition: Literal["economic", "retained_feedback"] = "economic"
        self._renewable_packet: PreparedRenewablePacket | None = None
        self._last_held_external: ExternalCycle | None = None
        self._renewable_clock = renewable_clock

    @property
    def renewable_packet_active(self) -> bool:
        return self._renewable_packet is not None

    def renewable_packet_basis(self) -> tuple[MultiDeviceState, tuple[TubeCommand, TubeCommand]] | None:
        """Return the actual state and two retained commands at a valid packet opening."""
        minute = self._archived_steps + len(self.steps)
        retained = self.plans[-1]
        offset = minute - retained.start_step
        if (
            self.domain.finite_backup is None
            or self.domain.device_command_events
            or self.renewable_packet_active
            or retained.tracking is not None
            or not isinstance(self.state, MultiDeviceState)
            or not 0 <= offset < len(retained.commands) - 1
        ):
            return None
        return self.state, (retained.commands[offset], retained.commands[offset + 1])

    def release_persisted_history(self) -> None:
        """Discard replay rows already persisted by an offline evidence writer.

        The caller must save the complete rows and newly admitted plans first.
        Absolute step and plan indices keep their meaning in the saved evidence.
        A rolling execution that returns the in-memory journal keeps all history.
        """
        self._archived_steps += len(self.steps)
        self.steps.clear()
        self._archived_plans += len(self.plans) - 1
        del self.plans[:-1]

    def advance(
        self,
        observed: SingleForecastEnvelope,
        *,
        context_id: str,
        target: tuple[float, float],
        proposal: TubeCommand | None,
        proposal_failure: str = "",
        target_changed: bool = False,
        target_plan: UnifiedPlanCertificate | None = None,
        target_retained: bool = False,
        external: ExternalCycle | None = None,
        sample_step_seconds: float | None = None,
        command_energy_bounds: dict[str, tuple[float, float]] | None = None,
        renewable_packet: RenewablePacketProposal | None = None,
        renewable_revision: Callable[[RenewableRevisionInput], RenewableHoldSchedule | None] | None = None,
        recorded_renewable_revisions: tuple[RenewableRevisionDecision, ...] | None = None,
    ) -> UnifiedStep:
        if self.failure:
            raise ValueError(self.failure)
        k, domain = self._archived_steps + len(self.steps), self.domain
        if domain.finite_backup is not None and k >= len(domain.finite_backup.commands):
            raise ValueError("已到所选仿真结束时刻，有限时段备用证书已到期")
        if context_id != domain.context_id:
            raise ValueError(
                "network, authorization, dynamics or forecast context changed"
            )
        if k == 0 and domain.opening_renewable_availability and (
            external is None or external.source != "captured_profile_with_native_variation" or external.event_ids
        ):
            raise ValueError("opening availability requires the native held profile without execution events")
        if domain.research.separate_held_renewable_availability and external is not None and (
            external.source != "captured_profile_with_native_variation" or external.event_ids
        ):
            raise ValueError("separate renewable availability requires the native held profile without execution events")
        validate_unified_observation(domain, k, observed)
        bus_index = {b: i for i, b in enumerate(domain.network.buses)} if external is not None else {}
        if external is not None:
            if external.resource_ids != tuple(
                r.resource_id for r in domain.devices.resources
            ):
                raise ValueError("external resource axis differs")
            if external.bus_ids != domain.network.buses:
                raise ValueError("external load axis differs")
            start = external.samples[0]
            if any(
                load.p_mw.low != start.load_p_mw[bus_index[load.bus]]
                or load.q_mvar.low != start.load_q_mvar[bus_index[load.bus]]
                for load in observed.loads
            ):
                raise ValueError("external load differs from control observation")
            known = {g.resource_id: g.minimum_available_mw for g in observed.generation}
            if any(
                known[r.resource_id] != external.samples[0].available_mw[i]
                for i, r in enumerate(domain.devices.resources)
                if r.kind in ("wind", "pv")
            ):
                raise ValueError(
                    "external availability differs from control observation"
                )
        if not tube_contains(self.expected, self.state):
            raise ValueError("actual state left the retained certified continuation")
        if renewable_packet is not None or self._renewable_packet is not None:
            if (
                proposal is not None or target_plan is not None or command_energy_bounds
                or external is None or not isinstance(self.state, MultiDeviceState)
                or (renewable_packet is not None and self._renewable_packet is not None)
            ):
                raise ValueError("renewable packet conflicts with the current minute's command source")
            if renewable_packet is not None:
                try:
                    self._renewable_packet = prepare_renewable_packet(
                        domain, self.plans[-1], self.state, k, renewable_packet, self._renewable_clock,
                    )
                except ValueError as error:
                    proposal_failure = f"renewable packet not admitted: {error}"
            if self._renewable_packet is not None:
                return self._advance_renewable_packet(
                    k, observed, target, external, self.state, renewable_revision, recorded_renewable_revisions,
                )
        if recorded_renewable_revisions:
            raise ValueError("renewable revision evidence has no admitted packet")
        plan, reason = self.plans[-1], proposal_failure
        offset = k - plan.start_step
        disposition = "backup" if offset < len(plan.commands) else "terminal"
        replacement: UnifiedPlanCertificate | None = None
        feedback_disposition = self.feedback_disposition
        accepted_fraction = 0.0
        if target_plan is not None:
            previous_tracking = self.plans[-1].tracking
            if (
                previous_tracking is not None
                and k < previous_tracking.guaranteed_until_step
                and target != self.target
            ):
                raise ValueError(
                    "an active accepted tracking promise cannot be replaced before its expiry"
                )
            if target_retained and (self.target is None or target != self.target):
                raise ValueError(
                    "retained target renewal cannot change the accepted target"
                )
            tracking = target_plan.tracking
            if (
                tracking is None
                or target_plan.start_step != k
                or target_plan.initial != point_box(self.state)
            ):
                raise ValueError(
                    "target admission does not inherit the completed actual state"
                )
            if target != (tracking.target_p_mw, tracking.target_q_mvar):
                raise ValueError(
                    "target differs from its admitted tracking certificate"
                )
            expected_deadline = (
                self.deadline if target == self.target else k + domain.response_steps
            )
            if tracking.deadline_step != expected_deadline:
                raise ValueError(
                    "target admission changed the original response deadline"
                )
            # A new proof must cover the old promise's remaining evaluation cycles.
            if (
                previous_tracking is not None
                and k < previous_tracking.guaranteed_until_step
                and tracking.guaranteed_until_step
                < previous_tracking.guaranteed_until_step
            ):
                raise ValueError(
                    "target admission shortens an active tracking guarantee"
                )
            if tracking.standby_goal is None:
                recomputed = certify_tracking_target(
                    domain, point_box(self.state), k, tracking.guaranteed_until_step, tracking.deadline_step,
                    target, tracking.nominal, require_task=self.task_required,
                )
            else:
                recomputed = standby_target(domain, self.state, k, tracking.guaranteed_until_step, target,
                                            tracking.nominal, target, tracking.deadline_step, self.task_required,
                                            fixed_goal=tracking.standby_goal)
            if recomputed != target_plan:
                raise ValueError("target admission certificate does not recompute")
            plan, offset, disposition = target_plan, 0, "economic"
            replacement, accepted_fraction = target_plan, 1.0
            feedback_disposition = (
                "retained_feedback" if target_retained else "economic"
            )
        tracking = plan.tracking
        feedback_policy = tracking is not None and offset < len(tracking.policies)
        if proposal is not None and not feedback_policy:
            backup = (
                plan.commands[offset]
                if offset < len(plan.commands)
                else domain.terminal_command
            )
            candidates = [proposal]
            try:
                model = device_model_at(domain, k)
                # Reject malformed/out-of-capability commands. For admissible
                # setpoints repair only response/next-step constraints locally.
                validate_device_box(
                    model,
                    point_box(
                        self.state.model_copy(
                            update={
                                "p_mw": proposal.p_mw,
                                "q_mvar": proposal.q_mvar,
                            }
                        )
                    ),
                )
                local = approach_device_command(
                    model,
                    self.state,
                    proposal,
                    next_model=device_model_at(domain, k + 1),
                )
                if local != proposal:
                    candidates.append(local)
                # Device-block alternatives retain unrelated commands. Each
                # receives the full tail proof; no partial acceptance is used.
                for i in range(len(model.resources)):
                    candidates.append(
                        TubeCommand(
                            p_mw=tuple(
                                backup.p_mw[j] if j == i else p
                                for j, p in enumerate(local.p_mw)
                            ),
                            q_mvar=tuple(
                                backup.q_mvar[j] if j == i else q
                                for j, q in enumerate(local.q_mvar)
                            ),
                        )
                    )
            except ValueError:
                pass
            for candidate in candidates:
                try:
                    replacement = certify_unified_plan(
                        domain,
                        point_box(self.state),
                        k,
                        (candidate,),
                        require_task=self.task_required,
                    )
                except ValueError as exc:
                    reason = str(exc)
                else:
                    accepted_fraction = 1.0 if candidate == proposal else 0.0
                    if candidate != proposal:
                        reason = (
                            "candidate repaired by certified local device allocation"
                        )
                    plan, offset, disposition = replacement, 0, "economic"
                    break
        deadline = self.deadline
        if self.target is None or (target_changed and target != self.target):
            deadline = k + domain.response_steps
        prepared = prepare_certified_cycle(
            domain,
            self.state,
            plan.initial if replacement is not None else self.expected,
            k,
            plan,
            observed,
        )
        requests = tuple(e for e in active_device_commands(domain.device_command_events, k)
                         if e.event_id not in self.released_commands)
        manual_adopted = False
        manual_reason = ""
        shortened = False
        if requests:
            try:
                candidate_plan, manual_cycle, manual_reason, shortened = admit_command(
                    domain, self.state, k, plan, prepared, observed, requests,
                    command_energy_bounds or {}, self.task_required,
                )
            except ValueError as exc:
                manual_reason = str(exc)
            else:
                if candidate_plan is not None:
                    plan, offset, replacement = candidate_plan, 0, candidate_plan
                prepared = manual_cycle
                manual_adopted = True
        command, after = prepared.command, prepared.predicted_endpoint
        if prepared.feedback_policy:
            disposition, accepted_fraction = feedback_disposition, 1.0
        if manual_adopted:
            disposition = "scheduled_command"
        p, q = prepared.endpoint_network.pcc_p_mw, prepared.endpoint_network.pcc_q_mvar
        assert p is not None and q is not None
        track = (
            max(abs(p.low - target[0]), abs(p.high - target[0])) <= domain.p_band_mw
            and max(abs(q.low - target[1]), abs(q.high - target[1]))
            <= domain.q_band_mvar
        )
        loads = {load.bus: load for load in observed.loads}
        simulation = simulate_execution_path(
            device_model_at(domain, k),
            self.state,
            command,
            domain.network,
            tuple(loads[bus].p_mw for bus in domain.network.buses),
            tuple(loads[bus].q_mvar for bus in domain.network.buses),
            start_seconds=k * 60,
            context_id=domain.context_id,
            external=external,
            step_seconds=sample_step_seconds,
            receiving_branches=domain.execution_receiving_branches if external else (),
        )
        if external is not None:
            after = simulation.device.samples[-1].state
            metric = simulation.tracking_endpoint
            p, q = metric.pcc_p_mw, metric.pcc_q_mvar
            track = (
                metric.status == "certified"
                and p is not None
                and q is not None
                and max(abs(p.low - target[0]), abs(p.high - target[0]))
                <= domain.p_band_mw
                and max(abs(q.low - target[1]), abs(q.high - target[1]))
                <= domain.q_band_mvar
            )
        row = UnifiedStep(
            step=k,
            before=self.state,
            after=after,
            command=command,
            proposed_command=proposal,
            candidate_fraction=accepted_fraction,
            observed=observed,
            disposition=disposition,
            proposal_reason=reason,
            plan_index=self._archived_plans + len(self.plans) - int(replacement is None),
            plan_offset=offset,
            requested_p_mw=target[0],
            requested_q_mvar=target[1],
            deadline_step=deadline,
            pcc_p_mw=p,
            pcc_q_mvar=q,
            tracking_certified=track,
            tracking_committed=(feedback_policy if domain.records_tracking_commitments else None),
            cycle_evidence=prepared,
            simulation=simulation,
            device_command_receipts=command_receipts(
                domain.devices, requests, k, adopted=manual_adopted, command=command,
                after=after, reason=manual_reason, confirmed=not simulation.failure, released_early=shortened,
            ),
            command_energy_bounds=(command_energy_bounds or {}) if requests else {},
        )
        if replacement is not None:
            self.plans.append(replacement)
            self.feedback_disposition = feedback_disposition
            self.task_required = (
                self.task_required or replacement.task_continuation is not None
            )
        self.steps.append(row)
        if shortened:
            self.released_commands.update(e.event_id for e in requests)
        self.state = after
        self.expected = prepared.expected_next
        self.deadline = deadline
        self.target = target if feedback_policy or not domain.records_tracking_commitments else None
        if external is not None:
            try:
                checks = forecast_excursions(domain, k, observed, external)
                excursion = None
                if domain.research.recertify_forecast_excursions:
                    violations = tuple(checks)
                    if violations:
                        excursion = min(violations, key=lambda item: item.second)
                        row = row.model_copy(update={"first_forecast_excursion": excursion})
                    # Actual point and interval AC evidence takes precedence over
                    # a failed forecast premise when explaining a physical stop.
                    if simulation.failure:
                        raise ValueError(simulation.failure)
                    for item in violations:
                        if item.constraint in ("boundary_load", "boundary_availability", "opening_availability"):
                            raise ObservationOutsideForecast(FAILURE_REASONS[item.constraint])
                else:
                    violation = next(checks, None)
                    if violation is not None:
                        raise ObservationOutsideForecast(FAILURE_REASONS[violation.constraint])
                    if simulation.failure:
                        raise ValueError(simulation.failure)
                if domain.protected_energy_schedule is not None:
                    domain.protected_energy_schedule.check_energy(k + 1, point_box(after))
                nominal_successor = excursion is None and after == prepared.predicted_endpoint
                retained_successor = (
                    domain.research.retain_certified_external_successor
                    and domain.finite_backup is not None
                    and tube_contains(prepared.expected_next, after)
                )
                if nominal_successor or retained_successor:
                    # Past excursions remain on the row. Actual path, boundary
                    # measurements and protected energy have already passed;
                    # containment retains the existing proof of the future tail.
                    row = row.model_copy(update={"external_continuation": "certified"})
                    self.steps[-1] = row
                    return row
                if (
                    plan.tracking is not None
                    and plan.tracking.guaranteed_until_step > k + 1
                ):
                    if plan.tracking.standby_goal is not None:
                        successor = standby_target(domain, after, k + 1, plan.tracking.guaranteed_until_step,
                                                   target, plan.tracking.nominal, target, deadline,
                                                   self.task_required, fixed_goal=plan.tracking.standby_goal)
                        if successor is None:
                            raise ValueError("standby tracking continuation no longer certified")
                    else:
                        successor = certify_tracking_target(
                            domain, point_box(after), k + 1, plan.tracking.guaranteed_until_step, deadline,
                            target, plan.tracking.nominal, require_task=self.task_required,
                        )
                else:
                    successor = certify_unified_plan(
                        domain, point_box(after), k + 1, require_task=self.task_required
                    )
                self.plans.append(successor)
                self.expected = successor.initial
                row = row.model_copy(update={"external_continuation": "certified"})
            except ValueError as exc:
                self.failure = "external continuation unproven: " + str(exc)
                self.assumption_violated = isinstance(exc, ObservationOutsideForecast)
                row = row.model_copy(
                    update={
                        "external_continuation": "unproven",
                        "external_failure": self.failure,
                        "device_command_receipts": command_receipts(
                            domain.devices, requests, k, adopted=manual_adopted, command=command,
                            after=after, reason=self.failure if manual_adopted else manual_reason, confirmed=False,
                        ),
                    }
                )
            self.steps[-1] = row
        return row

    def _advance_renewable_packet(
        self,
        minute: int,
        observed: SingleForecastEnvelope,
        target: tuple[float, float],
        external: ExternalCycle,
        before: MultiDeviceState,
        revise: Callable[[RenewableRevisionInput], RenewableHoldSchedule | None] | None,
        replay: tuple[RenewableRevisionDecision, ...] | None,
    ) -> UnifiedStep:
        packet = self._renewable_packet
        assert packet is not None
        domain, plan = self.domain, self.plans[-1]
        assert isinstance(domain.devices, MultiDeviceModel)
        opening = minute == packet.start_minute
        previous = self._last_held_external
        if not opening and (
            previous is None
            or previous.source_sha256 != external.source_sha256
            or previous.policy != external.policy
            or previous.samples[-1] != external.samples[0]
        ):
            self.failure = "renewable packet has inconsistent measured inputs at the shared minute"
            raise ValueError(self.failure)
        try:
            packet, decisions = revise_renewable_packet_minute(
                packet, minute, domain.devices, external, self._renewable_clock, revise, replay,
            )
            simulation = execute_renewable_packet_minute(domain, packet, minute, before, external)
        except ValueError as error:
            self.failure = "renewable packet execution unproven: " + str(error)
            raise ValueError(self.failure) from error
        after = simulation.device.samples[-1].state
        p, q = simulation.tracking_endpoint.pcc_p_mw, simulation.tracking_endpoint.pcc_q_mvar
        assessed = simulation.tracking_endpoint.status == "certified"
        deadline = minute + domain.response_steps if self.target is None or self.target != target else self.deadline
        try:
            if simulation.failure:
                raise ValueError(simulation.failure)
            check_renewable_packet_forecast(packet, minute, external)
            if domain.protected_energy_schedule is not None:
                domain.protected_energy_schedule.check_energy(minute + 1, point_box(after))
        except ValueError as error:
            self.failure = "renewable packet continuation unproven: " + str(error)
        row = UnifiedStep(
            step=minute,
            before=before,
            after=after,
            observed=observed,
            command=plan.commands[minute - plan.start_step],
            disposition="economic",
            plan_index=self._archived_plans + len(self.plans) - 1,
            plan_offset=minute - plan.start_step,
            requested_p_mw=target[0],
            requested_q_mvar=target[1],
            deadline_step=deadline,
            pcc_p_mw=p,
            pcc_q_mvar=q,
            tracking_certified=(
                assessed and p is not None and q is not None
                and max(abs(p.low - target[0]), abs(p.high - target[0])) <= domain.p_band_mw
                and max(abs(q.low - target[1]), abs(q.high - target[1])) <= domain.q_band_mvar
            ),
            tracking_committed=False if domain.records_tracking_commitments else None,
            simulation=simulation,
            renewable_packet_admission=packet.admission if opening else None,
            renewable_revisions=decisions,
            external_continuation="unproven" if self.failure else "certified",
            external_failure=self.failure,
        )
        self.steps.append(row)
        self.state = after
        self.expected = point_box(after)
        self.deadline = deadline
        self.target = None if domain.records_tracking_commitments else target
        self._last_held_external = external if opening else None
        self._renewable_packet = packet if opening else None
        return row


def verify_unified_execution(evidence: UnifiedExecution) -> None:
    """Recompute mathematical certificates and execution; reject altered claims."""
    if (
        evidence.version not in ("unified-single-v8", "unified-single-v9")
        or evidence.domain.version != evidence.version
    ):
        raise ValueError("historical execution requires the archived model")
    clear_tracking_cache()
    UnifiedExecution.model_validate(evidence.model_dump())
    for proposal in evidence.economic_proposals:
        validate_pq_proposal(evidence.domain, proposal)
    if not evidence.plans:
        if evidence.status == "passed" or evidence.steps:
            raise ValueError("executed evidence has no initial certified continuation")
        if evidence.domain.finite_backup is not None:
            try:
                UnifiedSingleController(evidence.domain, evidence.initial)
            except ValueError as exc:
                if str(exc) != evidence.reason:
                    raise ValueError("finite backup failure differs from its record") from exc
            else:
                raise ValueError("recorded finite backup failure does not reproduce")
        return
    controller = UnifiedSingleController(evidence.domain, evidence.initial)
    if (
        controller.terminal_proof_digest != evidence.terminal_proof_digest
        or controller.plans[0] != evidence.plans[0]
    ):
        raise ValueError("initial or terminal certificate does not recompute")
    admissions = {a.start_step: a for a in evidence.target_admissions}
    if len(admissions) != len(evidence.target_admissions):
        raise ValueError("duplicate target admission")
    proposals = {p.start_step: p for p in evidence.economic_proposals}
    for row in evidence.steps:
        if row.plan_index not in (len(controller.plans), len(controller.plans) - 1):
            raise ValueError("certificate adoption order differs")
        target = (row.requested_p_mw, row.requested_q_mvar)
        plan = None
        retained = False
        if row.step in admissions:
            admission = admissions.pop(row.step)
            proposal = proposals.get(row.step)
            retained = admission.origin == "retained"
            target_end, short = evidence.domain.automatic_window(
                row.step, evidence.requested_steps, evidence.update_steps,
            )
            if short or row.step not in evidence.domain.planning_starts(evidence.requested_steps, evidence.update_steps):
                raise ValueError("target admission outside its automatic scheduling window")
            if retained:
                old = controller.plans[-1].tracking
                if (
                    old is None
                    or controller.target is None
                    or (admission.requested_p_mw, admission.requested_q_mvar)
                    != controller.target
                    or admission.nominal != old.nominal
                    or admission.end_step
                    != target_end
                    or (
                        proposal is not None
                        and proposal.command is not None
                        and proposal.result.status == "passed"
                    )
                ):
                    raise ValueError(
                        "retained renewal differs from the accepted target or solver failure"
                    )
                requested = controller.target
                nominal = old.nominal
            elif (
                proposal is None
                or proposal.command is None
                or (
                    admission.end_step
                    != target_end
                    or admission.origin != proposal.target_origin
                    or admission.nominal != proposal.command
                    or (admission.requested_p_mw, admission.requested_q_mvar)
                    != (proposal.target_p_mw, proposal.target_q_mvar)
                )
            ):
                raise ValueError(
                    "target admission differs from its economic/external request"
                )
            else:
                assert proposal is not None and proposal.command is not None
                requested = (proposal.target_p_mw, proposal.target_q_mvar)
                nominal = proposal.command
            expected = admit_tracking_target(
                evidence.domain,
                controller.state,
                row.step,
                admission.end_step,
                requested,
                nominal,
                admission.origin,
                controller.target,
                controller.deadline,
                require_task=controller.task_required,
            )
            if expected != admission:
                raise ValueError("target admission does not recompute")
            plan = admission.plan
        replay = controller.advance(
            row.observed,
            context_id=evidence.domain.context_id,
            target=target,
            proposal=row.proposed_command,
            proposal_failure=row.proposal_reason,
            target_changed=controller.target != target,
            target_plan=plan,
            target_retained=retained,
            external=row.simulation.external if row.simulation else None,
            sample_step_seconds=row.simulation.device.step_seconds
            if row.simulation and not row.simulation.external
            else None,
            command_energy_bounds=row.command_energy_bounds,
            renewable_packet=row.renewable_packet_admission.proposal if row.renewable_packet_admission else None,
            recorded_renewable_revisions=row.renewable_revisions,
        )
        # Old results did not persist preparation details. Recompute their original
        # fields exactly; when details are present they must also match in full.
        if row.cycle_evidence is None:
            replay = replay.model_copy(update={"cycle_evidence": None})
        if row.simulation is None:
            replay = replay.model_copy(update={"simulation": None})
        if replay != row or controller.plans != list(
            evidence.plans[: len(controller.plans)]
        ):
            raise ValueError(
                "recorded command, response, target deadline or AC evidence does not recompute"
            )
    if controller.plans != list(evidence.plans):
        raise ValueError("unexecuted certificate recorded as adopted")
    if controller.failure:
        legacy_stop = not evidence.assess_all_windows and not evidence.domain.research.recertify_forecast_excursions
        status = "assumption_violated" if controller.assumption_violated or legacy_stop else "unproven"
        if evidence.status != status or evidence.reason != controller.failure:
            raise ValueError("external stop conclusion differs from replay")
    if admissions:
        raise ValueError("unexecuted target admission recorded")
    if evidence.hard_task != assess_hard_task(
        evidence.domain, evidence.plans, evidence.steps, evidence.status
    ):
        raise ValueError(
            "hard task assessment differs from the executed certificate chain"
        )
    UnifiedExecution.model_validate(evidence.model_dump())
