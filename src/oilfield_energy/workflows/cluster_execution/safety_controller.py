"""One cluster commit authority, retaining a jointly certified continuation."""

# pyright: strict
from fractions import Fraction as F

from oilfield_energy.modules.control.api import (
    execute_cluster_device_command,
)
from oilfield_energy.modules.dispatch.api import observe_reserve_recovery
from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective, ReserveRecoveryTask
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import (
    point_box,
    tube_contains,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceState,
    TubeCommand,
)
from oilfield_energy.modules.studies.api import (
    active_device_commands,
    check_command_energy,
    simulate_execution_path,
)
from oilfield_energy.modules.studies.contracts import ExecutionTrace, ExternalCycle, ExternalSample

from .contracts_reserve import (
    ReserveActivationCommand,
    ReserveClusterCertificate,
    ReserveDeliveryObservation,
)
from .contracts_safety import (
    ClusterContinuation,
    ClusterForecast,
    ClusterReserveEvent,
    ClusterSafetyDomain,
    ClusterSafetyEvidence,
    ClusterSafetyStep,
)
from .economic_recovery import (
    ScaleRejectedEconomic,
    recover_import_headroom,
    recover_regional_cost_channels,
)
from .finite_backup import (
    FiniteBackupBuilder,
    certify_finite_initial,
    certify_finite_step,
    rejoin_finite_backup,
)
from .loss_recovery import (
    LossVoltageSelector,
    preserve_active_schedule,
    recover_observed_loss_channels,
    require_loss_improvement,
)
from .reserve_delivery import observe_reserve_delivery
from .safety_activation import activation_commands, certify_event
from .safety_certificates import (
    certify_continuation,
    certify_step,
    construct_initial_continuation,
    settled,
)
from .safety_commands import commands_for_endpoints, scaled_economic_commands
from .safety_network import (
    NetworkCertificateCache,
    bind_cluster_domain,
    forecast_at,
    model_at,
    nodal_demands,
)
from .safety_reserve import certify_state_reserve
from .safety_verification import verify_task_deadlines
from .scheduled_commands import cluster_command_candidates, cluster_command_receipts


def _sample_forecast(sample: ExternalSample) -> ClusterForecast:
    return ClusterForecast(
        load_p_mw=tuple(PowerInterval(low=v, high=v) for v in sample.load_p_mw),
        load_q_mvar=tuple(PowerInterval(low=v, high=v) for v in sample.load_q_mvar),
        available_mw=sample.available_mw,
    )


def _unproven_joint_interval(domain: ClusterSafetyDomain, traces: tuple[ExecutionTrace, ...]) -> int | None:
    pf = F(domain.pf_target)
    for metrics in zip(*(t.interval_network for t in traces), strict=True):
        if any(m.pcc_p_mw is None or m.pcc_q_mvar is None for m in metrics):
            raise ValueError("joint second interval network unproven")
        p_low = sum((F(m.pcc_p_mw.low) for m in metrics if m.pcc_p_mw), F(0))
        p_high = sum((F(m.pcc_p_mw.high) for m in metrics if m.pcc_p_mw), F(0))
        q_low = sum((F(m.pcc_q_mvar.low) for m in metrics if m.pcc_q_mvar), F(0))
        q_high = sum((F(m.pcc_q_mvar.high) for m in metrics if m.pcc_q_mvar), F(0))
        if (
            p_high > F(domain.import_limit_mw)
            or p_low < 0
            or max(abs(q_low), abs(q_high)) ** 2 * pf**2 > p_low**2 * (1 - pf**2)
        ):
            return int(metrics[0].elapsed_seconds)
    return None


class ClusterSafetyController:
    """Proof induction does not assume the next optimizer succeeds.

    Every replacement is certified before publication. The retained command is
    used on candidate failure, without resetting state, energy or deadlines.
    """

    def __init__(self, domain: ClusterSafetyDomain, *, build_finite_backup: FiniteBackupBuilder | None = None):
        domain = bind_cluster_domain(domain)
        self.domain = domain
        self.minute = 0
        self.states = tuple(r.initial for r in domain.regions)
        self.finite = domain.policy.terminal_boundary == "study_end"
        self._finite_network = NetworkCertificateCache(domain) if self.finite else None
        if self.finite:
            if build_finite_backup is None:
                raise ValueError("finite cluster execution requires a certified backup through the study end")
            self.plan = certify_finite_initial(domain, build_finite_backup)
            self.terminal, self.terminal_digest = (), ""
        else:
            self.terminal, self.terminal_digest, self.plan = construct_initial_continuation(domain)
        self.initial_plan = self.plan
        self.plans = [] if self.finite else [self.plan]
        self.steps: list[ClusterSafetyStep] = []
        self.tasks: dict[tuple[str, str], ReserveRecoveryTask] = {}
        self.task_history: list[ReserveRecoveryTask] = []
        self.observations: list[ReserveClusterCertificate] = []
        self.failure = ""
        self.events: list[ClusterReserveEvent] = []
        self.active_event: ClusterReserveEvent | None = None
        self.previous_activation: tuple[ReserveActivationCommand, ...] = ()
        self._candidate_key: (
            tuple[int, tuple[DeviceState, ...], tuple[TubeCommand, ...]] | None
        ) = None
        self._candidate_plan: ClusterContinuation | None = None
        self.observe_reserve()

    def certify_candidate(
        self, proposal: tuple[TubeCommand, ...]
    ) -> ClusterContinuation:
        if self.active_event is not None:
            raise ValueError("accepted reserve event owns the current control interval")
        key = (self.minute, self.states, proposal)
        if key == self._candidate_key and self._candidate_plan is not None:
            verify_task_deadlines(
                self.domain, self._candidate_plan, tuple(self.tasks.values())
            )
            return self._candidate_plan
        plan = self._recertify_plan(proposal)
        verify_task_deadlines(self.domain, plan, tuple(self.tasks.values()))
        # Planning admission and actual adoption often ask for the identical
        # proof at the same completed state. Never reuse across a clock/state/
        # command change. The immutable domain and terminal belong to this owner.
        self._candidate_key, self._candidate_plan = key, plan
        return plan

    def _recertify_plan(self, proposal: tuple[TubeCommand, ...] | None = None) -> ClusterContinuation:
        state = tuple(point_box(s) for s in self.states)
        if self.finite:
            return rejoin_finite_backup(
                self.domain, self.plan, self.minute, state, proposal, network_verifier=self._finite_network,
            )
        return certify_continuation(self.domain, state, self.minute, self.terminal, self.terminal_digest, proposal)

    def _adopt_plan(self, plan: ClusterContinuation) -> None:
        self.plan = plan
        # Finite replacements, including storage return paths, are rebuilt
        # deterministically from the original schedule and recorded commands.
        if not self.finite:
            self.plans.append(plan)

    def commands_for_endpoints(
        self, targets: tuple[TubeCommand, ...]
    ) -> tuple[TubeCommand, ...]:
        """Economic targets are proposals under the same declared physical model."""
        return commands_for_endpoints(self.domain, self.states, self.minute, targets)

    def accept_reserve_event(self) -> ClusterReserveEvent:
        if not self.reserve_call_ready:
            raise ValueError(
                "new reserve call is locked until full recovery and recertification"
            )
        event = certify_event(
            self.domain,
            self.states,
            self.minute,
            self.terminal,
            self.terminal_digest,
            len(self.events) + 1,
        )
        self.events.append(event)
        self.active_event = event
        self.previous_activation = ()
        return event

    def _advance_reserve(
        self,
        observed: tuple[ClusterForecast, ...],
        requests: tuple[float, ...],
        external: tuple[ExternalCycle, ...] | None = None,
    ) -> ClusterSafetyStep:
        event = self.active_event
        assert event is not None
        command, activation = activation_commands(
            self.domain,
            event,
            self.states,
            observed,
            self.minute,
            requests,
            self.previous_activation,
        )
        proof = certify_step(
            self.domain, tuple(point_box(s) for s in self.states), command, self.minute
        )
        after = tuple(
            execute_cluster_device_command(model_at(r, self.minute), s, u)
            for r, s, u in zip(self.domain.regions, self.states, command, strict=True)
        )
        if not all(
            tube_contains(b, s)
            for b, s in zip(event.successor.initial, after, strict=True)
        ):
            raise ValueError("reserve response escaped the accepted event envelope")
        simulation = self._simulate(command, observed, external)
        after = tuple(t.device.samples[-1].state for t in simulation)
        step = ClusterSafetyStep(
            minute=self.minute,
            source="reserve",
            observed=observed,
            before=self.states,
            after=after,
            commands=command,
            path=proof,
            activation=activation,
            simulation=simulation,
        )
        self.steps.append(step)
        self.states = after
        self.minute += 1
        self.previous_activation = activation
        if self.minute == event.end_minute:
            self.plan = event.successor
            self.plans.append(self.plan)
            self.active_event = None
        try:
            step = step.model_copy(update={"reserve": self.observe_reserve()})
        except ValueError as exc:
            if external is None:
                raise
            self.failure = str(exc)
            step = step.model_copy(
                update={
                    "external_continuation": "unproven",
                    "external_failure": self.failure,
                }
            )
        self.steps[-1] = step
        if not self.failure:
            self._recertify_external(step)
        return self.steps[-1]

    def _simulate(
        self,
        commands: tuple[TubeCommand, ...],
        observed: tuple[ClusterForecast, ...],
        external: tuple[ExternalCycle, ...] | None = None,
        *,
        individual: bool = False,
    ) -> tuple[ExecutionTrace, ...]:
        if external is not None and len(external) != len(self.domain.regions):
            raise ValueError("external region axis differs")
        if external and len({a.policy.step_seconds for a in external}) != 1:
            raise ValueError("cluster members must share the same sampling step")
        if external is not None and any(
            a.resource_ids != tuple(x.resource_id for x in r.devices.resources)
            for r, a in zip(self.domain.regions, external, strict=True)
        ):
            raise ValueError("external resource axis differs")
        if external is not None and any(
            a.samples[0].available_mw[i] != o.available_mw[i]
            for r, o, a in zip(self.domain.regions, observed, external, strict=True)
            for i, x in enumerate(r.devices.resources)
            if x.kind in ("wind", "pv")
        ):
            raise ValueError("external availability differs from control observation")
        grouped = bool(
            not individual and self.domain.policy.group_native_ac and external and external[0].policy.step_seconds == 1
        )
        traces = tuple(
            simulate_execution_path(
                model_at(r, self.minute),
                state,
                command,
                r.network,
                obs.load_p_mw,
                obs.load_q_mvar,
                start_seconds=self.minute * 60,
                context_id=self.domain.context_id,
                external=external[i] if external is not None else None,
                receiving_branches=r.required_receiving_branches if external is not None else (),
                parent_receiving_branches=r.required_parent_receiving_branches if external is not None else (),
                group_native_ac=grouped,
            )
            for i, (r, state, command, obs) in enumerate(
                zip(self.domain.regions, self.states, commands, observed, strict=True)
            )
        )
        if grouped and not any(t.failure for t in traces) and _unproven_joint_interval(self.domain, traces) is not None:
            # Independent regional time hulls may lose cross-region cancellation.
            return self._simulate(commands, observed, external, individual=True)
        return traces

    def _recertify_external(self, step: ClusterSafetyStep) -> None:
        if not any(t.external is not None for t in step.simulation):
            return
        if step.source == "reserve":
            policy = self.domain.delivery_policy
            assert policy is not None
            delivery: list[ReserveDeliveryObservation] = []
            for r, state, trace, activation in zip(
                self.domain.regions,
                step.after,
                step.simulation,
                step.activation,
                strict=True,
            ):
                assert trace.external is not None
                last = trace.external.samples[-1]
                observed = _sample_forecast(last)
                p, q = nodal_demands(
                    r, point_box(state), observed, exclude_storage=True
                )
                i = next(
                    i for i, x in enumerate(r.devices.resources) if x.kind == "storage"
                )
                delivery.append(
                    observe_reserve_delivery(
                        r.network,
                        p,
                        q,
                        r.network.buses.index(r.devices.resources[i].bus),
                        state.p_mw[i],
                        activation.requested_pcc_up_mw,
                        policy.pcc_tolerance_mw,
                    )
                )
            step = step.model_copy(update={"actual_reserve_delivery": tuple(delivery)})
            self.steps[-1] = step
        try:
            if any(t.failure for t in step.simulation):
                raise ValueError(
                    "second-level trajectory unproven: "
                    + "; ".join(t.failure for t in step.simulation if t.failure)
                )
            external = tuple(t.external for t in step.simulation if t.external is not None)
            if len(external) != len(self.domain.regions) or any(
                len(t.interval_network) != 60 // cycle.policy.step_seconds
                for t, cycle in zip(step.simulation, external, strict=True)
            ):
                raise ValueError("joint external trajectory is incomplete")
            event_regions = self._event_regions(external if step.source != "reserve" else None)
            excursion = self.validate_observation(
                tuple(_sample_forecast(cycle.samples[-1]) for cycle in external),
                event_regions=event_regions,
            )
            if event_regions:
                excursion |= any(
                    self.validate_observation(
                        tuple(_sample_forecast(sample) for sample in points),
                        event_regions=event_regions, interior_minute=step.minute,
                    )
                    for points in zip(*(cycle.samples[1:-1] for cycle in external), strict=True)
                )
            if excursion:
                step = step.model_copy(update={"forecast_excursion": True})
                self.steps[-1] = step
            end_second = _unproven_joint_interval(self.domain, step.simulation)
            if end_second is not None:
                if step.simulation[0].device.step_seconds == 1:
                    # Preserve the recorded reason for historical one-second replay.
                    raise ValueError(f"joint capacity/power-factor unproven in second {end_second - 1}")
                raise ValueError(f"joint capacity/power-factor unproven in interval ending at {end_second}s")
            if step.source == "reserve":
                if not all(d.certified for d in step.actual_reserve_delivery):
                    raise ValueError("actual endpoint reserve delivery unproven")
                if any(t.device.interventions for t in step.simulation):
                    raise ValueError(
                        "accepted reserve call lost its frozen-resource response certificate"
                    )
                self.steps[-1] = step.model_copy(
                    update={"external_continuation": "certified"}
                )
                return
            if not step.forecast_excursion and all(
                actual
                == execute_cluster_device_command(
                    model_at(r, step.minute), before, command
                )
                for r, before, command, actual in zip(
                    self.domain.regions,
                    step.before,
                    step.commands,
                    step.after,
                    strict=True,
                )
            ):
                # Nominal successor containment was checked before committing.
                # Reuse its still-valid proof instead of searching the same tail.
                self.steps[-1] = step.model_copy(
                    update={"external_continuation": "certified"}
                )
                return
            replacement = self._recertify_plan()
            verify_task_deadlines(self.domain, replacement, tuple(self.tasks.values()))
            self._adopt_plan(replacement)
            self.steps[-1] = step.model_copy(
                update={"external_continuation": "certified"}
            )
        except ValueError as exc:
            self.failure = "external continuation unproven: " + str(exc)
            self.steps[-1] = step.model_copy(
                update={
                    "external_continuation": "unproven",
                    "external_failure": self.failure,
                }
            )

    def observe_reserve(self) -> ReserveClusterCertificate | None:
        c = certify_state_reserve(
            self.domain, tuple(point_box(s) for s in self.states), self.minute
        )
        if c is None:
            return None
        self.observations.append(c)
        policy = self.domain.reserve_policy
        assert policy is not None
        for r in self.domain.regions:
            for direction in ("up", "down"):
                key = (r.region, direction)
                prior = self.tasks.get(key)
                task = observe_reserve_recovery(
                    prior,
                    region=r.region,
                    direction=direction,
                    minute=self.minute,
                    required_mw=r.required_reserve_mw,
                    recovery_minutes=policy.recovery_minutes,
                    adequate=True if c.status == "certified" else None,
                    reason=c.reason,
                )
                if task is not None:
                    self.tasks[key] = task
                    if task != prior:
                        self.task_history.append(task)
        if any(
            t.status != "recovered" and t.deadline_minute <= self.minute
            for t in self.tasks.values()
        ):
            raise ValueError(
                "original reserve recovery deadline has no actual certificate"
            )
        retained = self.active_event.successor if self.active_event else self.plan
        verify_task_deadlines(self.domain, retained, tuple(self.tasks.values()))
        return c

    def _event_regions(self, cycles: tuple[ExternalCycle, ...] | None) -> frozenset[str]:
        if not cycles or not self.domain.policy.replay_external_excursions:
            return frozenset()
        return frozenset(r.region for r, cycle in zip(self.domain.regions, cycles, strict=True) if cycle.event_ids)

    def validate_observation(
        self, observed: tuple[ClusterForecast, ...], *, event_regions: frozenset[str] = frozenset(),
        interior_minute: int | None = None,
    ) -> bool:
        excursion = False
        if len(observed) != len(self.domain.regions):
            raise ValueError("observed region axis differs")
        for r, o in zip(self.domain.regions, observed, strict=True):
            if interior_minute is not None and r.region not in event_regions:
                continue
            f = forecast_at(r, self.minute if interior_minute is None else interior_minute)
            if (
                len(o.load_p_mw) != len(f.load_p_mw)
                or len(o.load_q_mvar) != len(f.load_q_mvar)
                or len(o.available_mw) != len(f.available_mw)
            ):
                raise ValueError("observed resource axis differs")
            if any(x.low != x.high for x in o.load_p_mw + o.load_q_mvar):
                raise ValueError("control observation requires point-valued loads")
            if any(
                x.low < b.low or x.high > b.high
                for x, b in zip(
                    o.load_p_mw + o.load_q_mvar,
                    f.load_p_mw + f.load_q_mvar,
                    strict=True,
                )
            ):
                if r.region not in event_regions:
                    raise ValueError("actual disturbance left the declared load domain")
                excursion = True
            if any(
                x.kind in ("wind", "pv") and a < b
                for x, a, b in zip(
                    r.devices.resources, o.available_mw, f.available_mw, strict=True
                )
            ):
                if r.region not in event_regions:
                    raise ValueError("actual generation left the declared firm domain")
                excursion = True
        return excursion

    def advance(
        self,
        observed: tuple[ClusterForecast, ...],
        proposal: tuple[TubeCommand, ...] | None,
        reason: str = "",
        *,
        reserve_requests: tuple[float, ...] | None = None,
        external: tuple[ExternalCycle, ...] | None = None,
        command_energy_bounds: dict[str, dict[str, tuple[float, float]]] | None = None,
        scale_rejected_economic: ScaleRejectedEconomic = False,
        select_loss_options: LossVoltageSelector | None = None,
        allow_loss_recovery: bool = True,
    ) -> ClusterSafetyStep:
        if self.failure:
            raise ValueError(self.failure)
        if self.plan.valid_until_minute is not None and self.minute >= self.plan.valid_until_minute:
            raise ValueError("finite cluster backup ends at the declared study boundary")
        excursion = self.validate_observation(
            observed, event_regions=self._event_regions(external) if self.active_event is None else frozenset(),
        )
        requests = active_device_commands(self.domain.device_command_events, self.minute)
        if self.active_event is not None:
            if reserve_requests is None:
                raise ValueError(
                    "accepted reserve event requires its current call signal"
                )
            step = self._advance_reserve(observed, reserve_requests, external)
            if requests:
                step = step.model_copy(update={"device_command_receipts": cluster_command_receipts(
                    self.domain, step, requests, adopted=False, reason="已接纳的备用调用持有本周期执行权",
                )})
                self.steps[-1] = step
            return step
        if reserve_requests is not None:
            raise ValueError("reserve signal has no accepted event")
        offset = self.minute - self.plan.start_minute
        expected = (
            self.plan.initial
            if offset == 0
            else self.plan.steps[offset - 1].endpoints
            if offset <= len(self.plan.steps)
            else self.plan.terminal
        )
        if not all(
            tube_contains(b, s) for b, s in zip(expected, self.states, strict=True)
        ):
            raise ValueError("actual cluster state left its retained continuation")
        source = "backup" if offset < len(self.plan.commands) else "terminal"
        replacement = None
        manual_reason = ""
        if requests:
            base = proposal or (
                self.plan.commands[offset] if offset < len(self.plan.commands) else self.terminal
            )
            try:
                candidates = cluster_command_candidates(self.domain, self.states, base, requests, self.minute)
            except ValueError as exc:
                candidates, manual_reason = (), str(exc)
            for index, candidate in enumerate(candidates):
                try:
                    admitted = self.certify_candidate(candidate)
                    for region, endpoint in zip(self.domain.regions, admitted.steps[0].endpoints, strict=True):
                        check_command_energy(endpoint, (command_energy_bounds or {}).get(region.region, {}))
                except ValueError as exc:
                    manual_reason = str(exc)
                    continue
                replacement, offset, source = admitted, 0, "scheduled_command"
                manual_reason = "通过集群联合执行校核" if index == 0 else "按可用能力及响应约束调整后通过集群联合执行校核"
                break
        if proposal is not None and replacement is None:
            dispatch = proposal
            try:
                if (
                    self.finite and not requests and not command_energy_bounds
                    and isinstance(scale_rejected_economic, ClusterIntervalObjective)
                    and scale_rejected_economic.mode == "loss"
                ):
                    dispatch = preserve_active_schedule(self.domain, self.plan.commands[offset], proposal)
                admitted = self.certify_candidate(dispatch)
                if (
                    self.finite and not requests and not command_energy_bounds
                    and isinstance(scale_rejected_economic, ClusterIntervalObjective)
                ):
                    require_loss_improvement(
                        self.domain, self.states, observed, self.minute, self.plan, dispatch,
                        voltage_budget_pu2=scale_rejected_economic.voltage_budget_pu2,
                    )
                replacement = admitted
                if dispatch != proposal:
                    reason += " 局部网损比较保留储能有功和风光出力下界，联合校核其余调节。"
            except ValueError as exc:
                reason = str(exc)
                if scale_rejected_economic and self.finite and not requests and not command_energy_bounds:
                    retained = self.plan.commands[offset]
                    description = ""
                    if (
                        self.domain.policy.recover_storage_schedule and not self.domain.device_command_events
                        and not isinstance(scale_rejected_economic, ClusterIntervalObjective)
                    ):
                        replacement = recover_import_headroom(
                            self.domain, self.minute, exc, retained, proposal, self.certify_candidate,
                        )
                        if replacement is not None:
                            description = "按联合受电上限缩减储能新增受电需求。"
                    if isinstance(scale_rejected_economic, ClusterIntervalObjective) and allow_loss_recovery:
                        try:
                            replacement = recover_observed_loss_channels(
                                self.domain,
                                self.states,
                                observed,
                                self.minute,
                                self.plan,
                                dispatch,
                                self.certify_candidate,
                                voltage_budget_pu2=scale_rejected_economic.voltage_budget_pu2,
                                select_loss_options=select_loss_options,
                            )
                        except (ValueError, RuntimeError, FloatingPointError, OverflowError) as error:
                            reason += f" 网损比较失败：{error}"
                        else:
                            if replacement is None:
                                reason += " 未取得预计网损下降且满足规划电压预算的分区调整。"
                            else:
                                description = "按开端量测与发布预测比较网损后分区接纳，保留备用储能有功。"
                    elif replacement is None and scale_rejected_economic == "regional_cost":
                        replacement = recover_regional_cost_channels(
                            self.domain, retained, proposal, self.certify_candidate,
                        )
                        if replacement is not None:
                            description = "按区域分别接纳获证的风光增发及无功调整，保留备用储能有功。"
                    if replacement is None and not isinstance(scale_rejected_economic, ClusterIntervalObjective):
                        for candidate, description in scaled_economic_commands(self.domain, retained, proposal):
                            try:
                                replacement = self.certify_candidate(candidate)
                            except ValueError:
                                continue
                            break
                    if replacement is not None:
                        reason = f"原指令未通过接纳校核。{description}重新取得整段过渡和后续备用证明。原因为：{reason}"
            if replacement is not None:
                offset = 0
                source = "economic"
        # A rejected dispatch must leave the joint selector its independent
        # SVG options. Without a selector keep the requested directions.
        if (
            (proposal is None or select_loss_options is not None)
            and replacement is None and self.finite and not requests
            and not command_energy_bounds and not excursion and allow_loss_recovery
            and isinstance(scale_rejected_economic, ClusterIntervalObjective)
            and scale_rejected_economic.mode == "loss"
        ):
            try:
                replacement = recover_observed_loss_channels(
                    self.domain, self.states, observed, self.minute, self.plan, None,
                    self.certify_candidate, voltage_budget_pu2=scale_rejected_economic.voltage_budget_pu2,
                    select_loss_options=select_loss_options,
                )
            except (ValueError, RuntimeError, FloatingPointError, OverflowError) as error:
                reason += f" 本地无功方案未获证：{error}"
            if replacement is not None:
                offset, source = 0, "economic"
                reason += " 按开端量测和发布预测接纳本地 SVG 调整，联合复核网损、电压和备用接续。"
        plan = replacement or self.plan
        command = (
            plan.commands[offset] if offset < len(plan.commands) else self.terminal
        )
        # Recompute the selected actual step. This guards corrupted/stale tails;
        # it does not rely on a fresh optimization or a fresh return search.
        start = tuple(point_box(s) for s in self.states)
        proof = (certify_finite_step(self.domain, start, command, self.minute, network_verifier=self._finite_network)
                 if self.finite else certify_step(self.domain, start, command, self.minute))
        after = tuple(
            execute_cluster_device_command(model_at(r, self.minute), s, u)
            for r, s, u in zip(self.domain.regions, self.states, command, strict=True)
        )
        retained_end = (
            plan.steps[offset].endpoints if offset < len(plan.steps) else plan.terminal
        )
        if not all(
            tube_contains(b, s) for b, s in zip(retained_end, after, strict=True)
        ):
            raise ValueError("cluster response escaped its certified successor set")
        simulation = self._simulate(command, observed, external)
        after = tuple(t.device.samples[-1].state for t in simulation)
        before = self.states
        step = ClusterSafetyStep(
            minute=self.minute,
            forecast_excursion=excursion,
            source=source,
            observed=observed,
            reason=reason,
            before=before,
            after=after,
            commands=command,
            path=proof,
            simulation=simulation,
        )
        if replacement is not None:
            self._adopt_plan(replacement)
        self.states = after
        self.steps.append(step)
        self.minute += 1
        try:
            step = step.model_copy(update={"reserve": self.observe_reserve()})
        except ValueError as exc:
            if external is None:
                raise
            self.failure = str(exc)
            step = step.model_copy(
                update={
                    "external_continuation": "unproven",
                    "external_failure": self.failure,
                }
            )
        self.steps[-1] = step
        if not self.failure:
            self._recertify_external(step)
        if requests:
            step = self.steps[-1]
            self.steps[-1] = step.model_copy(update={
                "device_command_receipts": cluster_command_receipts(
                    self.domain, step, requests, adopted=source == "scheduled_command", reason=manual_reason,
                ),
                "command_base_proposal": proposal,
                "command_energy_bounds": command_energy_bounds or {},
            })
        return self.steps[-1]

    @property
    def reserve_call_ready(self) -> bool:
        """Preflight only: recovered tasks, terminal state and response/support.

        True does not certify the next call's return. accept_reserve_event must
        still construct that event's whole-call enclosure and common successor.
        """
        if self.finite or self.active_event is not None or not settled(
            self.domain, tuple(point_box(s) for s in self.states), self.terminal
        ):
            return False
        c = certify_state_reserve(
            self.domain, tuple(point_box(s) for s in self.states), self.minute
        )
        return (
            c is not None
            and c.status == "certified"
            and all(t.status == "recovered" for t in self.tasks.values())
        )

    def evidence(self) -> ClusterSafetyEvidence:
        return ClusterSafetyEvidence(
            domain=self.domain,
            initial_continuation=self.initial_plan,
            continuations=tuple(self.plans),
            steps=tuple(self.steps),
            reserve_events=tuple(self.events),
            task_history=tuple(self.task_history),
            failure=self.failure,
        )
