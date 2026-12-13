"""Projection of the single-region economic planning request."""

from dataclasses import replace

from oilfield_energy.modules.control.contracts import (
    DeviceCheckpoint,
    DynamicTrackingPolicy,
)
from oilfield_energy.modules.dispatch.contracts import (
    JOINT_PQ_MODEL,
    ComputationQualityPolicy,
    PQPlanningInput,
    ReactivePlanningPolicy,
)
from oilfield_energy.modules.resources.contracts import DeviceState
from oilfield_energy.modules.studies.contracts import (
    DisturbanceSettings,
    SamplingStepSeconds,
    SecondInputPolicy,
)
from oilfield_energy.workflows.cluster_execution.contracts import ExecutionPolicy
from oilfield_energy.workflows.simulation.contracts_numerical import ProjectCase
from oilfield_energy.workflows.single_execution.api import planning_ceilings
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

from .cluster_reactive import with_reactive_planning


def prepare_joint_pq(
    domain: UnifiedDomain,
    state: DeviceState,
    *,
    step: int,
    periods: int,
    interval: int,
    polygon_sides: int,
    policy: ReactivePlanningPolicy,
) -> PQPlanningInput:
    """Bind the common minute planner to the actual checkpoint and forecast."""
    transition = min(interval, policy.transition_minutes)
    if int(transition) != transition:
        raise ValueError("joint P/Q transition must contain whole execution minutes")
    return PQPlanningInput(
        version=JOINT_PQ_MODEL,
        start_step=step,
        devices=domain.devices,
        initial=state,
        planning_steps=periods,
        planning_minutes=interval,
        elapsed_first=step % interval,
        transition_minutes=int(transition),
        p_ceiling_mw=planning_ceilings(domain, state, step, (step // interval + periods) * interval),
        polygon_sides=polygon_sides,
        reserve_fraction=policy.reserve_fraction,
    )


def single_execution_policy(
    quality: ComputationQualityPolicy | None = None,
    *,
    sample_step_seconds: SamplingStepSeconds = 1,
    disturbance: DisturbanceSettings | None = None,
) -> ExecutionPolicy:
    """Record common physical rules without enabling cluster coordination policies."""
    return ExecutionPolicy(
        second_inputs=SecondInputPolicy(step_seconds=sample_step_seconds, **(disturbance or DisturbanceSettings()).model_dump()),
        dynamic_tracking=DynamicTrackingPolicy(),
        reactive_planning=ReactivePlanningPolicy(),
        computation_quality=quality,
        device_capability_version="device-capability-v2",
        single_execution_version="unified-single-v8",
    )


def prepare_single_case(
    case: ProjectCase,
    region: str,
    *,
    storage_enabled: bool,
    policy: ExecutionPolicy,
    checkpoint: DeviceCheckpoint | None = None,
    joint_pq: PQPlanningInput | None = None,
) -> ProjectCase:
    """Select one region and build V2 rows from the declared completed state."""
    if policy.dynamic_tracking is None or policy.reactive_planning is None:
        raise ValueError(
            "independent V2 execution requires explicit planning and dynamics"
        )
    if policy.reactive_planning.version != "reactive-planning-v2":
        raise ValueError(
            "independent V2 execution requires the corrected reachability envelope"
        )
    grids = [mg for mg in case.microgrids if mg.name == region]
    if len(grids) != 1:
        raise ValueError("exactly one selected microgrid is required")
    selected = replace(
        case,
        microgrids=grids,
        reactive_plans={},
        joint_pq_plans={} if joint_pq is None else {region: joint_pq},
        # The minute-node P/Q witness owns the shared trajectory integral;
        # do not also impose the coarse reference-plan reachability rows.
        storage_reachability={},
        storage_window_targets={
            k: v for k, v in case.storage_window_targets.items() if k == region
        },
        storage_reserves={
            k: v for k, v in case.storage_reserves.items() if k == region
        },
    )
    if joint_pq is not None:
        if checkpoint is None:
            raise ValueError("joint P/Q planning requires the completed checkpoint")
        ids = tuple(r.resource_id for r in joint_pq.devices.resources)
        storage = grids[0].resource_id("storage", grids[0].storage.bus)
        if (
            tuple(checkpoint.active_power_mw.get(r) for r in ids)
            != joint_pq.initial.p_mw
            or tuple(checkpoint.reactive_power_mvar.get(r) for r in ids)
            != joint_pq.initial.q_mvar
            or joint_pq.initial_energy_mwh != {storage: checkpoint.storage_energy_mwh}
        ):
            raise ValueError(
                "joint P/Q initial state differs from the completed checkpoint"
            )
        return selected
    return with_reactive_planning(
        selected,
        policy=policy.reactive_planning,
        dynamics=policy.dynamic_tracking,
        checkpoints={} if checkpoint is None else {region: checkpoint},
        storage_enabled=storage_enabled,
        execution_step_minutes=policy.device_step_minutes,
    )
