"""Advance the transactional Shancheng controller on explicit telemetry."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Literal, cast

from .application_shancheng_planning import (
    ChannelRuntime,
    ControlPlan,
    build_control_plan,
    calculate_shancheng_capabilities,
    channel_emits,
)
from .contracts_shancheng import (
    ActiveRequest,
    ChannelAction,
    CommandDisposition,
    CommandEnvelope,
    ReactiveRequest,
    ShanchengCapabilityReport,
    ShanchengControlAlarm,
    ShanchengControlConfig,
    ShanchengControlDecision,
    ShanchengControlMode,
    ShanchengTelemetry,
    aware_utc,
    nonnegative,
)


class ShanchengCommandFactory:
    """Explicit simulation compatibility that generates complete metadata."""

    def __init__(
        self,
        source_id: str = "legacy-simulation",
        source_epoch: str | None = None,
        validity_seconds: float = 3600.0,
        *,
        new_id: Callable[[], str],
    ) -> None:
        if not isinstance(cast(object, source_id), str) or not source_id.strip():
            raise ValueError("source_id must be non-empty")
        validity = nonnegative("validity_seconds", validity_seconds)
        if validity <= 0.0:
            raise ValueError("validity_seconds must be positive")
        self._new_id = new_id
        self.source_id = source_id
        self.source_epoch = source_epoch or self._new_id()
        self.validity_seconds = validity
        self._active_sequence = 0
        self._reactive_sequence = 0

    def authorize(self, controller: "ShanchengController") -> None:
        controller.authorize_source_epoch(self.source_id, self.source_epoch)

    def make(
        self,
        *,
        now_utc: datetime,
        message_id: str | None = None,
        active_target_mw: float | None = None,
        reactive_target_mvar: float | None = None,
        enter_active_local: bool = False,
        enter_reactive_local: bool = False,
    ) -> CommandEnvelope:
        now = aware_utc("now_utc", now_utc)
        if enter_active_local and active_target_mw is not None:
            raise ValueError("active target and ENTER_LOCAL are mutually exclusive")
        if enter_reactive_local and reactive_target_mvar is not None:
            raise ValueError("reactive target and ENTER_LOCAL are mutually exclusive")
        active = None
        reactive = None
        if active_target_mw is not None or enter_active_local:
            self._active_sequence += 1
            active = ActiveRequest(
                sequence=self._active_sequence,
                action=(
                    ChannelAction.ENTER_LOCAL if enter_active_local else ChannelAction.SET_TARGET
                ),
                target_mw=active_target_mw,
            )
        if reactive_target_mvar is not None or enter_reactive_local:
            self._reactive_sequence += 1
            reactive = ReactiveRequest(
                sequence=self._reactive_sequence,
                action=(
                    ChannelAction.ENTER_LOCAL if enter_reactive_local else ChannelAction.SET_TARGET
                ),
                target_mvar=reactive_target_mvar,
            )
        return CommandEnvelope(
            source_id=self.source_id,
            source_epoch=self.source_epoch,
            message_id=message_id or self._new_id(),
            issued_at_utc=now,
            valid_until_utc=now + timedelta(seconds=self.validity_seconds),
            active_request=active,
            reactive_request=reactive,
        )


class ShanchengController:
    """Transactional P/Q controller with replay protection and fail-silent output."""

    def __init__(self, config: ShanchengControlConfig | None = None) -> None:
        self.config = config or ShanchengControlConfig()
        self._active = ChannelRuntime()
        self._reactive = ChannelRuntime()
        self._last_step_time: float | None = None
        self._authorized_epochs: dict[str, str] = {}
        self._last_seen: dict[
            tuple[str, str, Literal["p", "q"]],
            tuple[int, tuple[str, float | None]],
        ] = {}
        self._last_accepted: dict[tuple[str, str, Literal["p", "q"]], int] = {}

    @property
    def active_mode(self) -> ShanchengControlMode:
        return self._active.state

    @property
    def reactive_mode(self) -> ShanchengControlMode:
        return self._reactive.state

    def authorize_source_epoch(self, source_id: str, source_epoch: str) -> None:
        """Authorize a session established by an adapter or test harness."""
        for name, value in (("source_id", source_id), ("source_epoch", source_epoch)):
            if not isinstance(cast(object, value), str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        old_epoch = self._authorized_epochs.get(source_id)
        self._authorized_epochs[source_id] = source_epoch
        if old_epoch is not None and old_epoch != source_epoch:
            self._last_seen = {
                key: value for key, value in self._last_seen.items() if key[0] != source_id
            }
            self._last_accepted = {
                key: value for key, value in self._last_accepted.items() if key[0] != source_id
            }

    @staticmethod
    def _alarm(
        channel: Literal["p", "q"],
        code: str,
        message: str,
        requested: float | None = None,
        minimum: float | None = None,
        maximum: float | None = None,
    ) -> ShanchengControlAlarm:
        return ShanchengControlAlarm(
            channel=channel,
            code=code,
            message=message,
            requested_value=requested,
            minimum_value=minimum,
            maximum_value=maximum,
        )

    @staticmethod
    def _suspend(runtime: ChannelRuntime, state: ShanchengControlMode) -> None:
        if runtime.target is not None:
            runtime.suspended_target = runtime.target
        runtime.target = None
        runtime.state = state

    @staticmethod
    def _enter_local(runtime: ChannelRuntime) -> None:
        runtime.state = ShanchengControlMode.LOCAL
        runtime.target = None
        runtime.suspended_target = None
        runtime.accepted_at = None
        runtime.deadline = None

    def _channel_health(
        self,
        telemetry: ShanchengTelemetry,
        capabilities: ShanchengCapabilityReport,
        channel: Literal["p", "q"],
    ) -> tuple[bool, str | None]:
        if channel == "p":
            if not capabilities.active_valid:
                return False, "P_TELEMETRY_INVALID"
            feedback = telemetry.active_actuation
        else:
            if not capabilities.reactive_valid:
                return False, "Q_TELEMETRY_INVALID"
            feedback = telemetry.reactive_actuation
        if self.config.require_known_actuation_feedback and not feedback.execution_known:
            return False, f"{channel.upper()}_EXECUTION_UNKNOWN"
        return True, None

    def _apply_health_state(
        self,
        runtime: ChannelRuntime,
        channel: Literal["p", "q"],
        healthy: bool,
        reason: str | None,
        alarms: list[ShanchengControlAlarm],
    ) -> bool:
        was_output_block = runtime.state is ShanchengControlMode.OUTPUT_BLOCK
        if not healthy:
            if not was_output_block:
                self._suspend(runtime, ShanchengControlMode.OUTPUT_BLOCK)
                alarms.append(
                    self._alarm(
                        channel,
                        reason or f"{channel.upper()}_OUTPUT_BLOCKED",
                        "Channel output blocked because required information is uncertain",
                        requested=runtime.suspended_target,
                    )
                )
            return False
        if was_output_block:
            runtime.state = ShanchengControlMode.RECOVERY_INHIBIT
        return True

    def _mark_capability_loss(
        self,
        runtime: ChannelRuntime,
        channel: Literal["p", "q"],
        capabilities: ShanchengCapabilityReport,
        alarms: list[ShanchengControlAlarm],
    ) -> None:
        if not channel_emits(runtime.state):
            return
        was_local = runtime.state is ShanchengControlMode.LOCAL
        requested = runtime.target
        self._suspend(runtime, ShanchengControlMode.DEGRADED_HOLD)
        minimum = (
            capabilities.minimum_active_target_mw
            if channel == "p"
            else capabilities.minimum_reactive_target_mvar
        )
        maximum = (
            capabilities.maximum_active_target_mw
            if channel == "p"
            else capabilities.maximum_reactive_target_mvar
        )
        alarms.append(
            self._alarm(
                channel,
                f"{channel.upper()}_LOCAL_PLAN_INFEASIBLE"
                if was_local
                else f"{channel.upper()}_TARGET_BECAME_INFEASIBLE",
                "Control plan became infeasible; new writes are suspended",
                requested,
                minimum,
                maximum,
            )
        )

    def _revalidate_current_plan(
        self,
        telemetry: ShanchengTelemetry,
        capabilities: ShanchengCapabilityReport,
        alarms: list[ShanchengControlAlarm],
    ) -> None:
        plan = build_control_plan(
            telemetry, self.config, capabilities, self._active, self._reactive
        )
        if not plan.active_feasible:
            self._mark_capability_loss(self._active, "p", capabilities, alarms)
        if not plan.reactive_feasible:
            if (
                self._active.state is ShanchengControlMode.DISPATCH_TRACKING
                and self._reactive.state is ShanchengControlMode.DISPATCH_TRACKING
            ):
                self._mark_capability_loss(self._active, "p", capabilities, alarms)
            self._mark_capability_loss(self._reactive, "q", capabilities, alarms)
        if not plan.joint_feasible:
            # LOCAL is a writer too. No emitting mode may bypass the same
            # transition envelope; None never asserts a safe field state.
            self._mark_capability_loss(self._active, "p", capabilities, alarms)
            self._mark_capability_loss(self._reactive, "q", capabilities, alarms)

    def _process_timeout(
        self,
        runtime: ChannelRuntime,
        channel: Literal["p", "q"],
        now: float,
        healthy: bool,
        alarms: list[ShanchengControlAlarm],
    ) -> CommandDisposition:
        if runtime.deadline is None or now < runtime.deadline:
            return CommandDisposition.NONE
        if runtime.state is ShanchengControlMode.DISPATCH_TRACKING and healthy:
            self._enter_local(runtime)
            alarms.append(
                self._alarm(
                    channel,
                    f"{channel.upper()}_COMMAND_TIMEOUT",
                    "Dispatch command timed out and the healthy channel entered local mode",
                )
            )
            return CommandDisposition.TIMED_OUT
        if runtime.state in (
            ShanchengControlMode.DEGRADED_HOLD,
            ShanchengControlMode.OUTPUT_BLOCK,
            ShanchengControlMode.RECOVERY_INHIBIT,
        ):
            runtime.target = None
            runtime.suspended_target = None
            runtime.accepted_at = None
            runtime.deadline = None
            alarms.append(
                self._alarm(
                    channel,
                    f"{channel.upper()}_SUSPENDED_TARGET_EXPIRED",
                    "Suspended target expired without releasing the channel to local output",
                )
            )
            return CommandDisposition.SUSPENDED_EXPIRED
        return CommandDisposition.NONE

    def _attempt_recovery_transition(
        self,
        telemetry: ShanchengTelemetry,
        capabilities: ShanchengCapabilityReport,
        channel: Literal["p", "q"],
        healthy: bool,
    ) -> None:
        runtime = self._active if channel == "p" else self._reactive
        if runtime.state is not ShanchengControlMode.DEGRADED_HOLD or not healthy:
            return
        candidate_active = replace(self._active)
        candidate_reactive = replace(self._reactive)
        candidate = candidate_active if channel == "p" else candidate_reactive
        candidate.state = (
            ShanchengControlMode.LOCAL
            if runtime.suspended_target is None
            else ShanchengControlMode.DISPATCH_TRACKING
        )
        candidate.target = runtime.suspended_target
        candidate.suspended_target = None
        plan = build_control_plan(
            telemetry,
            self.config,
            capabilities,
            candidate_active,
            candidate_reactive,
        )
        if plan.feasible:
            runtime.state = ShanchengControlMode.RECOVERY_INHIBIT

    def _replay_status(
        self,
        command: CommandEnvelope,
        channel: Literal["p", "q"],
        request: ActiveRequest | ReactiveRequest,
    ) -> Literal["new", "duplicate", "stale", "collision", "unauthorized"]:
        if self._authorized_epochs.get(command.source_id) != command.source_epoch:
            return "unauthorized"
        key = (command.source_id, command.source_epoch, channel)
        seen = self._last_seen.get(key)
        if seen is not None:
            seen_sequence, seen_fingerprint = seen
            if request.sequence < seen_sequence:
                return "stale"
            if request.sequence == seen_sequence:
                return "duplicate" if request.fingerprint == seen_fingerprint else "collision"
        self._last_seen[key] = (request.sequence, request.fingerprint)
        return "new"

    def _freshness_status(
        self,
        command: CommandEnvelope,
        observed_at: datetime,
    ) -> Literal["fresh", "expired", "future"]:
        observed = aware_utc("observed_at_utc", observed_at)
        skew = timedelta(seconds=self.config.command_clock_skew_tolerance_seconds)
        if command.issued_at_utc > observed + skew:
            return "future"
        if command.valid_until_utc < observed - skew:
            return "expired"
        return "fresh"

    @staticmethod
    def _candidate_runtime(
        runtime: ChannelRuntime,
        request: ActiveRequest | ReactiveRequest,
        now: float,
        timeout: float,
    ) -> ChannelRuntime:
        candidate = replace(runtime)
        if request.action is ChannelAction.ENTER_LOCAL:
            ShanchengController._enter_local(candidate)
        else:
            candidate.state = ShanchengControlMode.DISPATCH_TRACKING
            candidate.target = (
                request.target_mw if isinstance(request, ActiveRequest) else request.target_mvar
            )
            candidate.suspended_target = None
            candidate.accepted_at = now
            candidate.deadline = now + timeout
        return candidate

    def _record_accepted(
        self,
        command: CommandEnvelope,
        channel: Literal["p", "q"],
        request: ActiveRequest | ReactiveRequest,
    ) -> None:
        key = (command.source_id, command.source_epoch, channel)
        self._last_accepted[key] = request.sequence

    def _protocol_alarm(
        self,
        channel: Literal["p", "q"],
        status: str,
    ) -> ShanchengControlAlarm:
        codes = {
            "duplicate": "COMMAND_DUPLICATE",
            "stale": "COMMAND_STALE",
            "collision": "SEQUENCE_COLLISION",
            "unauthorized": "SOURCE_EPOCH_NOT_AUTHORIZED",
            "expired": "COMMAND_EXPIRED",
            "future": "COMMAND_NOT_YET_VALID",
            "atomic": "ATOMIC_COMMAND_REJECTED",
        }
        return self._alarm(
            channel,
            codes[status],
            f"Command was not committed because protocol status is {status}",
        )

    @staticmethod
    def _status_disposition(status: str) -> CommandDisposition:
        if status == "duplicate":
            return CommandDisposition.DUPLICATE
        if status == "stale":
            return CommandDisposition.STALE
        if status == "expired":
            return CommandDisposition.EXPIRED
        return CommandDisposition.REJECTED

    def _candidate_alarm(
        self,
        channel: Literal["p", "q"],
        request: ActiveRequest | ReactiveRequest,
        plan: ControlPlan,
        capabilities: ShanchengCapabilityReport,
        conflicts_with_retained: bool,
    ) -> ShanchengControlAlarm:
        target = request.target_mw if isinstance(request, ActiveRequest) else request.target_mvar
        if conflicts_with_retained:
            other_letter = "Q" if channel == "p" else "P"
            return self._alarm(
                channel,
                f"{channel.upper()}_CONFLICTS_WITH_RETAINED_{other_letter}",
                "New request would invalidate the retained channel target",
                target,
            )
        own_feasible = plan.active_feasible if channel == "p" else plan.reactive_feasible
        if not own_feasible:
            minimum = (
                capabilities.minimum_active_target_mw
                if channel == "p"
                else capabilities.minimum_reactive_target_mvar
            )
            maximum = (
                capabilities.maximum_active_target_mw
                if channel == "p"
                else capabilities.maximum_reactive_target_mvar
            )
            return self._alarm(
                channel,
                f"{channel.upper()}_TARGET_OUT_OF_RANGE",
                "Target is outside current adjustable capability; no state was changed",
                target,
                minimum,
                maximum,
            )
        return self._alarm(
            channel,
            f"{channel.upper()}_JOINT_ENVELOPE_VIOLATION",
            "New request conflicts with the retained channel or wind P-Q envelope",
            target,
        )

    def _commit_single_request(
        self,
        telemetry: ShanchengTelemetry,
        capabilities: ShanchengCapabilityReport,
        command: CommandEnvelope,
        channel: Literal["p", "q"],
        request: ActiveRequest | ReactiveRequest,
        healthy: bool,
        now: float,
        alarms: list[ShanchengControlAlarm],
    ) -> CommandDisposition:
        if not healthy:
            alarms.append(
                self._alarm(
                    channel,
                    f"{channel.upper()}_COMMAND_BLOCKED",
                    "New request cannot be evaluated while the channel is blocked",
                )
            )
            return CommandDisposition.BLOCKED
        timeout = (
            self.config.active_timeout_minutes
            if channel == "p"
            else self.config.reactive_timeout_minutes
        )
        candidate = self._candidate_runtime(
            self._active if channel == "p" else self._reactive,
            request,
            now,
            timeout,
        )
        candidate_active = candidate if channel == "p" else replace(self._active)
        candidate_reactive = candidate if channel == "q" else replace(self._reactive)
        plan = build_control_plan(
            telemetry,
            self.config,
            capabilities,
            candidate_active,
            candidate_reactive,
        )
        if not plan.feasible:
            other = self._reactive if channel == "p" else self._active
            conflicts_with_retained = False
            if other.state is ShanchengControlMode.DISPATCH_TRACKING:
                local_other = ChannelRuntime()
                standalone_active = candidate if channel == "p" else local_other
                standalone_reactive = candidate if channel == "q" else local_other
                standalone = build_control_plan(
                    telemetry,
                    self.config,
                    capabilities,
                    standalone_active,
                    standalone_reactive,
                )
                conflicts_with_retained = standalone.feasible
            alarms.append(
                self._candidate_alarm(
                    channel,
                    request,
                    plan,
                    capabilities,
                    conflicts_with_retained,
                )
            )
            return CommandDisposition.REJECTED
        if channel == "p":
            self._active = candidate
        else:
            self._reactive = candidate
        self._record_accepted(command, channel, request)
        return (
            CommandDisposition.EXITED_TO_LOCAL
            if request.action is ChannelAction.ENTER_LOCAL
            else CommandDisposition.ACCEPTED
        )

    def _commit_atomic_requests(
        self,
        telemetry: ShanchengTelemetry,
        capabilities: ShanchengCapabilityReport,
        command: CommandEnvelope,
        active_request: ActiveRequest,
        reactive_request: ReactiveRequest,
        active_healthy: bool,
        reactive_healthy: bool,
        now: float,
        alarms: list[ShanchengControlAlarm],
    ) -> tuple[CommandDisposition, CommandDisposition]:
        if not active_healthy or not reactive_healthy:
            alarms.append(
                self._alarm(
                    "p",
                    "ATOMIC_COMMAND_BLOCKED",
                    "Combined P/Q command cannot be evaluated while a channel is blocked",
                )
            )
            return CommandDisposition.BLOCKED, CommandDisposition.BLOCKED
        candidate_active = self._candidate_runtime(
            self._active,
            active_request,
            now,
            self.config.active_timeout_minutes,
        )
        candidate_reactive = self._candidate_runtime(
            self._reactive,
            reactive_request,
            now,
            self.config.reactive_timeout_minutes,
        )
        plan = build_control_plan(
            telemetry,
            self.config,
            capabilities,
            candidate_active,
            candidate_reactive,
        )
        if not plan.feasible:
            alarms.append(
                self._alarm(
                    "p",
                    "JOINT_PQ_INFEASIBLE",
                    "Combined P/Q request failed joint proposal validation",
                    requested=active_request.target_mw,
                )
            )
            return CommandDisposition.REJECTED, CommandDisposition.REJECTED
        self._active = candidate_active
        self._reactive = candidate_reactive
        self._record_accepted(command, "p", active_request)
        self._record_accepted(command, "q", reactive_request)
        return (
            CommandDisposition.EXITED_TO_LOCAL
            if active_request.action is ChannelAction.ENTER_LOCAL
            else CommandDisposition.ACCEPTED,
            CommandDisposition.EXITED_TO_LOCAL
            if reactive_request.action is ChannelAction.ENTER_LOCAL
            else CommandDisposition.ACCEPTED,
        )

    def step(
        self,
        telemetry: ShanchengTelemetry,
        command: CommandEnvelope | None = None,
    ) -> ShanchengControlDecision:
        now = telemetry.elapsed_minutes
        if self._last_step_time is not None and now < self._last_step_time:
            raise ValueError("telemetry elapsed_minutes must be monotonic")
        self._last_step_time = now
        capabilities = calculate_shancheng_capabilities(telemetry, self.config)
        alarms: list[ShanchengControlAlarm] = []
        active_disposition = CommandDisposition.NONE
        reactive_disposition = CommandDisposition.NONE

        active_healthy, active_reason = self._channel_health(telemetry, capabilities, "p")
        reactive_healthy, reactive_reason = self._channel_health(telemetry, capabilities, "q")
        active_was_degraded = self._active.state is ShanchengControlMode.DEGRADED_HOLD
        reactive_was_degraded = self._reactive.state is ShanchengControlMode.DEGRADED_HOLD
        self._apply_health_state(self._active, "p", active_healthy, active_reason, alarms)
        self._apply_health_state(self._reactive, "q", reactive_healthy, reactive_reason, alarms)

        self._revalidate_current_plan(telemetry, capabilities, alarms)
        if active_was_degraded:
            self._attempt_recovery_transition(telemetry, capabilities, "p", active_healthy)
        if reactive_was_degraded:
            self._attempt_recovery_transition(telemetry, capabilities, "q", reactive_healthy)

        timed_out = self._process_timeout(self._active, "p", now, active_healthy, alarms)
        if timed_out is not CommandDisposition.NONE:
            active_disposition = timed_out
        timed_out = self._process_timeout(self._reactive, "q", now, reactive_healthy, alarms)
        if timed_out is not CommandDisposition.NONE:
            reactive_disposition = timed_out

        requests: dict[Literal["p", "q"], ActiveRequest | ReactiveRequest] = {}
        statuses: dict[Literal["p", "q"], str] = {}
        if command is not None:
            active_request, reactive_request = command.active_request, command.reactive_request
            if active_request is not None:
                requests["p"] = active_request
            if reactive_request is not None:
                requests["q"] = reactive_request
            for channel, request in requests.items():
                statuses[channel] = self._replay_status(command, channel, request)
            freshness = self._freshness_status(command, telemetry.observed_at_utc)
            if freshness != "fresh":
                for channel in requests:
                    if statuses[channel] == "new":
                        statuses[channel] = freshness

            atomic_requests = (
                (active_request, reactive_request)
                if self.config.same_message_atomic
                and active_request is not None
                and reactive_request is not None
                else None
            )
            protocol_failure = any(status != "new" for status in statuses.values())
            if atomic_requests is not None and protocol_failure:
                for channel, status in statuses.items():
                    if status == "new":
                        status = "atomic"
                    disposition = self._status_disposition(status)
                    if channel == "p":
                        active_disposition = disposition
                    else:
                        reactive_disposition = disposition
                    alarms.append(self._protocol_alarm(channel, status))
            elif atomic_requests is not None:
                active_disposition, reactive_disposition = self._commit_atomic_requests(
                    telemetry,
                    capabilities,
                    command,
                    *atomic_requests,
                    active_healthy,
                    reactive_healthy,
                    now,
                    alarms,
                )
            else:
                for channel in ("p", "q"):
                    request = requests.get(channel)
                    if request is None:
                        continue
                    status = statuses[channel]
                    if status != "new":
                        disposition = self._status_disposition(status)
                        alarms.append(self._protocol_alarm(channel, status))
                    else:
                        disposition = self._commit_single_request(
                            telemetry,
                            capabilities,
                            command,
                            channel,
                            request,
                            active_healthy if channel == "p" else reactive_healthy,
                            now,
                            alarms,
                        )
                    if channel == "p":
                        active_disposition = disposition
                    else:
                        reactive_disposition = disposition

        final_plan = build_control_plan(
            telemetry, self.config, capabilities, self._active, self._reactive
        )
        if not final_plan.feasible:
            self._revalidate_current_plan(telemetry, capabilities, alarms)
            final_plan = build_control_plan(
                telemetry, self.config, capabilities, self._active, self._reactive
            )
        if not final_plan.feasible:
            raise RuntimeError("infeasible device writes survived the final output gate")
        if (
            active_disposition is CommandDisposition.NONE
            and self._active.state is ShanchengControlMode.DISPATCH_TRACKING
        ):
            active_disposition = CommandDisposition.TRACKING
        elif (
            active_disposition is CommandDisposition.NONE
            and self._active.state is ShanchengControlMode.DEGRADED_HOLD
        ):
            active_disposition = CommandDisposition.SUSPENDED
        elif active_disposition is CommandDisposition.NONE and self._active.state in (
            ShanchengControlMode.OUTPUT_BLOCK,
            ShanchengControlMode.RECOVERY_INHIBIT,
        ):
            active_disposition = CommandDisposition.BLOCKED
        if (
            reactive_disposition is CommandDisposition.NONE
            and self._reactive.state is ShanchengControlMode.DISPATCH_TRACKING
        ):
            reactive_disposition = CommandDisposition.TRACKING
        elif (
            reactive_disposition is CommandDisposition.NONE
            and self._reactive.state is ShanchengControlMode.DEGRADED_HOLD
        ):
            reactive_disposition = CommandDisposition.SUSPENDED
        elif reactive_disposition is CommandDisposition.NONE and self._reactive.state in (
            ShanchengControlMode.OUTPUT_BLOCK,
            ShanchengControlMode.RECOVERY_INHIBIT,
        ):
            reactive_disposition = CommandDisposition.BLOCKED

        return ShanchengControlDecision(
            active_mode=self._active.state,
            reactive_mode=self._reactive.state,
            active_disposition=active_disposition,
            reactive_disposition=reactive_disposition,
            active_target_mw=self._active.target,
            reactive_target_mvar=self._reactive.target,
            active_suspended_target_mw=self._active.suspended_target,
            reactive_suspended_target_mvar=self._reactive.suspended_target,
            setpoints=final_plan.setpoints,
            capabilities=capabilities,
            alarms=tuple(alarms),
            command_id=command.message_id if command is not None else None,
        )
