"""Causal adapter to existing ADMM, strict AC realization and bounded recovery.

No ClusterSafetyController is created. The independent experiment methods own
task admission. The planner sees captured forecasts and the current frame only.
"""

import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, replace
from hashlib import sha256
from math import gcd
from time import perf_counter

import numpy as np
from threadpoolctl import threadpool_limits  # pyright: ignore[reportMissingTypeStubs]

from oilfield_energy.modules.control.contracts import DeviceCheckpoint
from oilfield_energy.modules.dispatch.api import cluster_import_tracking_margin
from oilfield_energy.modules.dispatch.contracts import (
    CoordinationNetworkCalibration,
    RegionalNetworkCandidate,
    ReserveRecoveryTask,
)
from oilfield_energy.modules.dispatch.contracts_coordination import ADMMConfig
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.modules.studies.contracts import CommunicationConfig
from oilfield_energy.workflows.baseline_study.contracts import (
    CandidateProposal,
    Frame,
    StudyInput,
)
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    project_cluster_endpoints,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterSafetyDomain,
    RegionalCalibrationFeedback,
)
from oilfield_energy.workflows.cluster_execution.contracts_coordination import (
    ADMMResult,
    ClusterReference,
)
from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase
from oilfield_energy.workflows.simulation.planning_security import (
    build_planning_security_trajectories,
)

from .admm_coordination import CoordinationWorkspace, run_admm_coordination
from .baseline_planner_contracts import HierarchicalPlannerSettings
from .cluster_execution import (
    RegionalPlanRequest,
    diagnose_regional_reference,
    realize_regional_plan,
)
from .cluster_reactive import with_reactive_planning
from .cluster_recovery import RegionalPlans, solve_with_reference_recovery
from .cluster_reserve import with_storage_reserves
from .cluster_rolling import (
    forecast_grid,
    reserve_forecast_tail,
    window_case,
    with_storage_reachability,
)
from .cluster_safety import build_cluster_safety_domain, firm_planning_case


def planner_domain(
    case: ProjectCase, settings: HierarchicalPlannerSettings
) -> ClusterSafetyDomain:
    domain = build_cluster_safety_domain(case, settings.policy, True)
    required = settings.required_reserves_mw
    if required and (
        len(required) != len(domain.regions)
        or any(not np.isfinite(x) or x <= 0 for x in required)
    ):
        raise ValueError("explicit reserve vector must cover every region")
    return bind_cluster_domain(
        domain.model_copy(
            update={
                "regions": tuple(
                    r.model_copy(
                        update={
                            "required_reserve_mw": required[i]
                            if required
                            else r.required_reserve_mw,
                            "recovery_deadline_minute": settings.original_deadline_minute
                            if settings.original_deadline_minute is not None
                            else r.recovery_deadline_minute,
                        }
                    )
                    for i, r in enumerate(domain.regions)
                )
            }
        )
    )


def candidate_configuration_parts(
    case: ProjectCase,
    domain: ClusterSafetyDomain,
    settings: HierarchicalPlannerSettings,
) -> tuple[str, str]:
    """Historical digest serialization, also exported as comparison provenance."""
    return (
        settings.model_dump_json(
            exclude=(
                (
                    {"coordination_ablation"}
                    if settings.coordination_ablation == "full"
                    else set[str]()
                )
                | (
                    {"minute_reference_tracking"}
                    if not settings.minute_reference_tracking
                    else set[str]()
                )
            )
        ),
        domain.context_id
        + json.dumps(asdict(case.assumptions), sort_keys=True)
        + repr(tuple(map(float, case.price_cny_per_mwh))),
    )


class HierarchicalCandidate:
    """Per-method planner instance; no future observed input or P admission gate."""

    def __init__(
        self,
        case: ProjectCase,
        domain: ClusterSafetyDomain,
        settings: HierarchicalPlannerSettings,
    ) -> None:
        self.case, self.domain, self.settings = (
            case,
            bind_cluster_domain(domain),
            settings,
        )
        expected = planner_domain(case, settings)
        if expected != self.domain:
            raise ValueError(
                "planner case/policy does not reproduce the experiment physical domain"
            )
        self.configuration_sha256 = sha256(
            "".join(candidate_configuration_parts(case, self.domain, settings)).encode()
        ).hexdigest()
        self._reference: tuple[int, CandidateProposal] | None = None
        # Opt-in session-owned convex solver state; never an execution certificate.
        self.workspace: CoordinationWorkspace | None = None
        self.stage_seconds: dict[str, float] = {}
        self.stage_observer: Callable[[str], None] | None = None

    @contextmanager
    def measure(self, name: str) -> Iterator[None]:
        begin = perf_counter()
        if self.stage_observer is not None:
            self.stage_observer(name)
        try:
            yield
        finally:
            self.stage_seconds[name] = (
                self.stage_seconds.get(name, 0.0) + perf_counter() - begin
            )

    def enable_numerical_reuse(self) -> None:
        self.workspace = CoordinationWorkspace()

    def begin_numerical_job(self) -> None:
        if self.workspace is not None:
            self.workspace.begin_job()

    def numerical_reuse_counts(self) -> tuple[int, int, int]:
        return (
            (
                self.workspace.builds,
                self.workspace.reuses,
                self.workspace.cross_job_reuses,
            )
            if self.workspace
            else (0, 0, 0)
        )

    def restore_reference(self, proposal: CandidateProposal) -> None:
        """Restore a previously recorded economic target, never a safety proof."""
        if (
            proposal.source != "hierarchical-admm-strict-ac-v1"
            or proposal.configuration_sha256 != self.configuration_sha256
            or proposal.commands is None
            or not proposal.plans
            or proposal.planning_step_minutes is None
            or proposal.window_end_minute is None
        ):
            raise ValueError("captured economic reference identity or grid differs")
        starts = {p.time_minutes[0] for p in proposal.plans if p.time_minutes}
        if tuple(p.region for p in proposal.plans) != tuple(
            r.region for r in self.domain.regions
        ):
            raise ValueError("captured economic reference regional axes differ")
        if len(starts) != 1 or any(
            not p.executable_plan or not p.time_minutes for p in proposal.plans
        ):
            raise ValueError("captured economic reference is not executable")
        start = next(iter(starts))
        if start != int(start) or start >= proposal.window_end_minute:
            raise ValueError("captured economic reference clock differs")
        self._reference = (int(start), proposal)

    def window(self, frame: Frame) -> tuple[ProjectCase, int]:
        policy = self.settings.policy
        start = frame.minute
        end = max(
            start + policy.horizon_minutes,
            max((t.deadline_minute + 1 for t in frame.tasks), default=start + 1),
        )
        step = gcd(self.settings.planning_minutes, end - start)
        step = gcd(step, start) if start else step
        for task in frame.tasks:
            if task.deadline_minute > start:
                step = gcd(step, task.deadline_minute - start)
        forecast_case = self.case
        if frame.forecast_release is not None:
            release = frame.forecast_release
            if (
                release.minute > start
                or abs(release.load_fraction) > self.domain.policy.load_relative_error
            ):
                raise ValueError(
                    "forecast release is future information or outside frozen domain"
                )
            forecast_case = replace(
                self.case,
                microgrids=[
                    replace(
                        mg,
                        load_p_mw={
                            b: np.multiply(v.copy(), 1 + release.load_fraction)
                            for b, v in mg.load_p_mw.items()
                        },
                        load_q_mvar={
                            b: np.multiply(v.copy(), 1 + release.load_fraction)
                            for b, v in mg.load_q_mvar.items()
                        },
                    )
                    for mg in self.case.microgrids
                ],
            )
        source = reserve_forecast_tail(forecast_grid(forecast_case, step), end)
        states = {
            r.region: s for r, s in zip(self.domain.regions, frame.states, strict=True)
        }
        window = window_case(
            source,
            start // step,
            end // step,
            {n: s.energy_mwh for n, s in states.items()},
            {m.name: m.storage.terminal_energy_mwh for m in self.case.microgrids},
        )
        tasks = {
            (t.region, t.task_id): ReserveRecoveryTask(
                region=t.region,
                direction=t.direction,
                first_minute=t.released_minute,
                deadline_minute=t.deadline_minute,
                last_observed_minute=start,
                required_mw=t.required_mw,
                status="recovering",
            )
            for t in frame.tasks
        }
        assert policy.storage_reserve is not None
        assert policy.dynamic_tracking is not None
        window = with_storage_reserves(
            window,
            policy.storage_reserve,
            end - start,
            start_minute=start,
            tasks=tasks,
            full_support=True,
            delivery_ramp_mw=policy.dynamic_tracking.p_ramp_mw_per_minute,
        )
        window = firm_planning_case(self.domain, window)
        if self.settings.profile == "A1":
            # Remove only intermediate energy progress; keep absolute endpoint,
            # capacity/response bounds and original terminal reserve reference.
            reserves = {}
            for mg in window.microgrids:
                reserve = window.storage_reserves[mg.name]
                deadline = min(
                    (t.deadline_minute for t in frame.tasks if t.region == mg.name),
                    default=start,
                )
                reserves[mg.name] = replace(
                    reserve,
                    energy_floor_mwh=tuple(
                        mg.storage.e_min_mwh if 0 < i * step < deadline - start else x
                        for i, x in enumerate(reserve.energy_floor_mwh)
                    ),
                    energy_ceiling_mwh=tuple(
                        mg.storage.e_max_mwh if 0 < i * step < deadline - start else x
                        for i, x in enumerate(reserve.energy_ceiling_mwh)
                    ),
                )
            window = replace(window, storage_reserves=reserves)
        checkpoints = {
            r.region: DeviceCheckpoint(
                minute=start,
                storage_energy_mwh=s.energy_mwh,
                storage_power_mw=s.p_mw[
                    next(
                        i
                        for i, x in enumerate(r.devices.resources)
                        if x.kind == "storage"
                    )
                ],
                active_power_mw={
                    x.resource_id: p
                    for x, p in zip(r.devices.resources, s.p_mw, strict=True)
                },
                reactive_power_mvar={
                    x.resource_id: q
                    for x, q in zip(r.devices.resources, s.q_mvar, strict=True)
                },
                gross_load_p_mw={
                    b: v.low for b, v in zip(r.network.buses, f.load_p_mw, strict=True)
                },
                gross_load_q_mvar={
                    b: v.low
                    for b, v in zip(r.network.buses, f.load_q_mvar, strict=True)
                },
            )
            for r, s, f in zip(
                self.domain.regions, frame.states, frame.observed, strict=True
            )
        }
        assert (
            policy.reactive_planning is not None
            and policy.storage_reachability is not None
        )
        window = with_reactive_planning(
            window,
            policy=policy.reactive_planning,
            dynamics=policy.dynamic_tracking,
            checkpoints=checkpoints,
            storage_enabled=True,
        )
        window = with_storage_reachability(
            window,
            policy=policy.storage_reachability,
            dynamics=policy.dynamic_tracking,
            checkpoints=checkpoints,
            storage_enabled=True,
            execution_step_minutes=1,
        )
        return window, step

    def __call__(self, frame: Frame, seconds: float) -> CandidateProposal:
        self.stage_seconds = {}
        # Same thread allocation for all methods, including ADMM/BLAS and the
        # existing strict regional realization. This is not a wall-time kill.
        with threadpool_limits(limits=1):
            if (
                self.settings.minute_reference_tracking
                and frame.minute % self.settings.policy.update_minutes
            ):
                return self.track_reference(frame)
            proposal = self.generate(frame, seconds)
            if proposal.commands is not None and proposal.plans:
                self._reference = (frame.minute, proposal)
            return proposal

    def track_reference(self, frame: Frame) -> CandidateProposal:
        """Issue the captured economic reference at each control minute.

        This is only a proposal. The common controller must certify the new
        command and its continuation from current actual states and old deadlines.
        No cached proposal is itself a backup or an execution certificate.
        """
        base = CandidateProposal(
            commands=None,
            source="hierarchical-minute-reference-v1",
            frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
            configuration_sha256=self.configuration_sha256,
        )
        if self._reference is None:
            return base.model_copy(update={"reason": "no captured economic reference"})
        start, captured = self._reference
        if (
            captured.planning_step_minutes is None
            or captured.window_end_minute is None
            or not start <= frame.minute < captured.window_end_minute
        ):
            return base.model_copy(
                update={"reason": "captured economic reference expired"}
            )
        index = (frame.minute - start) // captured.planning_step_minutes
        plans = {p.region: p for p in captured.plans}
        try:
            targets = tuple(
                TubeCommand(
                    p_mw=tuple(
                        plans[r.region].resource_p_mw[x.resource_id][index]
                        for x in r.devices.resources
                    ),
                    q_mvar=tuple(
                        plans[r.region].resource_q_mvar[x.resource_id][index]
                        for x in r.devices.resources
                    ),
                )
                for r in self.domain.regions
            )
            commands = project_cluster_endpoints(
                self.domain, frame.states, frame.minute, targets
            )
        except (KeyError, IndexError, ValueError) as exc:
            return base.model_copy(update={"reason": str(exc)})
        return base.model_copy(
            update={
                "commands": commands,
                "plans": captured.plans,
                "window_end_minute": captured.window_end_minute,
                "planning_step_minutes": captured.planning_step_minutes,
            }
        )

    def generate(self, frame: Frame, seconds: float) -> CandidateProposal:
        # Monotonic timing is owned by the adapter, not a hidden physical rule.
        from time import perf_counter

        started = perf_counter()
        cap = seconds * self.settings.candidate_budget_fraction

        def remaining() -> float:
            value = cap - (perf_counter() - started)
            if value <= 0:
                raise TimeoutError("hierarchical candidate budget exhausted")
            return value

        evidence = CandidateProposal(
            commands=None,
            source="hierarchical-admm-strict-ac-v1",
            frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
            configuration_sha256=self.configuration_sha256,
            objective_weights=tuple(
                (key, float(value))
                for key, value in asdict(self.case.assumptions).items()
                if "cost" in key or key == "loss_value_cny_per_mwh"
            )
            + (
                ("admm_local_q_regularization", ADMMConfig().local_q_regularization),
                (
                    "admm_local_ramp_regularization",
                    ADMMConfig().local_ramp_regularization,
                ),
            ),
        )
        try:
            remaining()
            with self.measure("window_model"):
                window, step = self.window(frame)
            policy = self.settings.policy
            # The original automatic solve escalation cannot exceed this declared
            # candidate share of the common budget. Joint recovery stays enabled.
            assert policy.network_coordination is not None
            policy = policy.model_copy(
                update={
                    "computation_quality": None,
                    "network_coordination": policy.network_coordination.model_copy(
                        update={"joint_time_limit_seconds": min(1800.0, remaining())}
                    ),
                }
            )
            names = tuple(m.name for m in window.microgrids)
            security = build_planning_security_trajectories(window, list(names))
            cfg = ADMMConfig(
                max_iterations=self.settings.admm_iterations,
                aggregate_pf_target=self.domain.pf_target,
                network_model="aggregate-v1"
                if self.settings.coordination_ablation == "A3"
                else "branch-flow-socp-v1",
                absolute_tolerance=self.settings.admm_absolute_tolerance,
                relative_tolerance=self.settings.admm_relative_tolerance,
            )

            def coordinate(
                current: Mapping[str, CoordinationNetworkCalibration] | None,
                margin: tuple[float, ...],
                candidates: tuple[RegionalNetworkCandidate, ...] = (),
            ) -> ADMMResult:
                with self.measure("coordination"):
                    remaining()
                    answer = run_admm_coordination(
                        replace(
                            window,
                            cluster_import_limit_mw=window.cluster_import_limit_mw
                            - cluster_import_tracking_margin(
                                region_count=len(names), tracking=policy.tracking_limits
                            ),
                        ),
                        names,
                        admm_config=replace(cfg, aggregate_pf_margin_mvar=margin),
                        communication_config=CommunicationConfig(),
                        p_grid_security_floors_mw={
                            n: security[n].effective_floor_mw for n in names
                        },
                        storage_enabled=True,
                        workspace=self.workspace,
                        loss_calibration=current,
                        network_candidates={c.region: c for c in candidates}
                        if candidates
                        else None,
                    )
                    remaining()
                    return answer

            def request(
                case: ProjectCase, name: str, ref: ClusterReference
            ) -> RegionalPlanRequest:
                return RegionalPlanRequest(
                    case,
                    name,
                    np.array(ref.p_references_mw[name], dtype=float, copy=True),
                    np.array(ref.q_references_mvar[name], dtype=float, copy=True),
                    True,
                    min(1800.0, remaining()),
                    policy,
                )

            def solve_regions(
                case: ProjectCase, ref: ClusterReference
            ) -> RegionalPlans:
                with self.measure("strict_realization"):
                    return {
                        n: realize_regional_plan(request(case, n, ref)) for n in names
                    }

            def diagnose(
                case: ProjectCase, ref: ClusterReference, number: int
            ) -> tuple[RegionalCalibrationFeedback, ...]:
                with self.measure("diagnosis"):
                    return tuple(
                        diagnose_regional_reference((request(case, n, ref), number))
                        for n in names
                    )

            with self.measure("recovery_inclusive"):
                recovered = solve_with_reference_recovery(
                    case=window,
                    policy=policy,
                    calibration=None,
                    coordinate=coordinate,
                    coordinate_candidates=coordinate,
                    aggregate_pf_target=self.domain.pf_target,
                    solve_regions=solve_regions,
                    diagnose_regions=diagnose,
                    storage_enabled=True,
                    allow_joint_recovery=self.settings.coordination_ablation != "A4",
                )
            evidence = evidence.model_copy(
                update={
                    "window_end_minute": frame.minute
                    + round(len(window.time_hours) * window.assumptions.dt_hours * 60),
                    "planning_step_minutes": step,
                    "recovery": recovered.report,
                }
            )
            if recovered.payload is None:
                return evidence.model_copy(update={"reason": recovered.report.reason})
            plans = recovered.payload.plans
            evidence = evidence.model_copy(
                update={
                    "plans": tuple(plans[n][0] for n in names if n in plans),
                    "admm_iterations": sum(
                        r.admm_iterations for r in recovered.report.rounds
                    ),
                }
            )
            missing = [n for n in names if n not in plans]
            if missing:
                reason = f"missing regional plans: {', '.join(missing)}"
                if recovered.report.reason:
                    reason = f"{recovered.report.reason}; {reason}"
                return evidence.model_copy(update={"reason": reason})
            remaining()
            if not recovered.report.accepted:
                return evidence.model_copy(update={"reason": recovered.report.reason})
            targets = tuple(
                TubeCommand(
                    p_mw=tuple(
                        plans[r.region][0].resource_p_mw[x.resource_id][0]
                        for x in r.devices.resources
                    ),
                    q_mvar=tuple(
                        plans[r.region][0].resource_q_mvar[x.resource_id][0]
                        for x in r.devices.resources
                    ),
                )
                for r in self.domain.regions
            )
            commands = project_cluster_endpoints(
                self.domain, frame.states, frame.minute, targets
            )
            remaining()
            return evidence.model_copy(update={"commands": commands})
        except (ValueError, RuntimeError, FloatingPointError, TimeoutError) as exc:
            return evidence.model_copy(update={"reason": str(exc)})


def candidate_for_study(
    case: ProjectCase, settings: HierarchicalPlannerSettings, study: StudyInput
) -> HierarchicalCandidate:
    """Validate the shared information/cost basis without retaining actual inputs."""
    candidate = HierarchicalCandidate(case, study.domain, settings)
    if study.settings.profile != settings.profile:
        raise ValueError("candidate and adoption ablation profiles differ")
    if candidate.configuration_sha256 != study.candidate_configuration_sha256:
        raise ValueError("planner configuration does not match frozen input")
    if (
        study.settings.horizon_minutes != settings.policy.horizon_minutes
        or study.settings.planning_interval_minutes
        != (1 if settings.minute_reference_tracking else settings.policy.update_minutes)
    ):
        raise ValueError("planner and experiment clocks differ")
    expected_prices = tuple(
        float(
            case.price_cny_per_mwh[
                min(int(k / (case.assumptions.dt_hours * 60)), len(case.time_hours) - 1)
            ]
        )
        for k in range(len(study.domain.regions[0].forecasts))
    )
    if study.forecast_prices_cny_per_mwh != expected_prices:
        raise ValueError("planner and library forecast prices differ")
    if (
        study.settings.throughput_cny_per_mwh
        != case.assumptions.storage_degradation_cny_per_mwh
        or study.settings.curtailment_cny_per_mwh
        != case.assumptions.curtailment_cost_cny_per_mwh
    ):
        raise ValueError("planner and evaluator operating cost coefficients differ")
    return candidate
