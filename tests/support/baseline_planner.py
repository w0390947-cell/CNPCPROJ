"""Small real-solver fixture, built from the explicit stationary research case."""

from dataclasses import replace
from oilfield_energy.bootstrap.adapters.baseline_planner_contracts import (
    HierarchicalPlannerSettings,
)
from oilfield_energy.bootstrap.adapters.cluster_safety import (
    build_cluster_safety_domain,
)
from oilfield_energy.modules.control.contracts import DynamicTrackingPolicy
from oilfield_energy.modules.dispatch.contracts import (
    StorageReservePolicy,
    ReserveDeliveryPolicy,
    StorageReachabilityPolicy,
    ReactivePlanningPolicy,
    NetworkCoordinationPolicy,
    CoordinationRecoveryPolicy,
)
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.contracts import (
    ExecutionPolicy,
    ClusterSafetyPolicy,
)
from tests.support.reserve_case import stationary_reserve_case


def planner_fixture():
    original = stationary_reserve_case()
    case = replace(
        original,
        microgrids=[
            replace(m, storage=replace(m.storage, e_initial_mwh=2.0))
            for m in original.microgrids
        ],
    )
    settings = HierarchicalPlannerSettings(
        policy=ExecutionPolicy(
            dynamic_tracking=DynamicTrackingPolicy(),
            cluster_safety=ClusterSafetyPolicy(),
            storage_reserve=StorageReservePolicy(),
            reserve_delivery=ReserveDeliveryPolicy(),
            storage_reachability=StorageReachabilityPolicy(),
            reactive_planning=ReactivePlanningPolicy(),
            network_coordination=NetworkCoordinationPolicy(),
            coordination_recovery=CoordinationRecoveryPolicy(max_recoordinations=1),
            second_inputs=SecondInputPolicy(load_fraction=0, renewable_fraction=0),
            horizon_minutes=5,
            update_minutes=5,
        ),
        planning_minutes=1,
        candidate_budget_fraction=0.8,
    )
    return case, build_cluster_safety_domain(case, settings.policy, True), settings
