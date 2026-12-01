"""Small explicit one-bus fixture; no economic/field validity claim."""

from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.resources.contracts import (
    TubeCommand,
    TubeDeviceModel,
    TubeResource,
    TubeState,
)
from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.modules.dispatch.contracts import (
    StorageReservePolicy,
    ReserveDeliveryPolicy,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterRegionDomain,
    ClusterSafetyDomain,
    ClusterSafetyPolicy,
)
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain
from oilfield_energy.workflows.baseline_study.contracts import (
    DeadlineTask,
    StudyInput,
    StudySettings,
)


def small_study(minutes=2, *, energy=2.0):
    model = TubeDeviceModel(
        resources=(
            TubeResource(
                resource_id="B",
                bus="0",
                kind="storage",
                p=Interval(low=-2, high=2),
                q=Interval(low=0, high=0),
                s_mva=2,
                alpha_p=0.5,
                ramp_p_mw=0.65,
            ),
        ),
        alpha_q=0.5,
        aggregate_q_ramp_mvar=0.9,
        step_minutes=1,
        energy_mwh=Interval(low=0.5, high=5),
        eta_charge=0.95,
        eta_discharge=0.95,
        context_id="fixture",
    )
    forecast = ClusterForecast(
        load_p_mw=(Interval(low=1, high=1),),
        load_q_mvar=(Interval(low=0, high=0),),
        available_mw=(2,),
    )
    network = RadialEnvelope(
        network_id="one-bus",
        buses=("0",),
        branches=(),
        slack=0,
        base_mva=20,
        slack_voltage_pu=1,
        shunt_q_mvar=(0,),
        voltage_min_pu=0.95,
        voltage_max_pu=1.05,
        pcc_min_mw=0.1,
        pcc_max_mw=3,
        pf_min=0.9,
    )
    region = ClusterRegionDomain(
        region="A",
        devices=model,
        network=network,
        initial=TubeState(p_mw=(0,), q_mvar=(0,), energy_mwh=energy),
        forecasts=(forecast,) * 4,
        required_reserve_mw=0.05,
        recovery_deadline_minute=15,
    )
    domain = bind_cluster_domain(
        ClusterSafetyDomain(
            context_id="pending",
            policy=ClusterSafetyPolicy(),
            regions=(region,),
            import_limit_mw=3,
            pf_target=0.95,
            reserve_policy=StorageReservePolicy(),
            delivery_policy=ReserveDeliveryPolicy(),
        )
    )
    zero = (TubeCommand(p_mw=(0,), q_mvar=(0,)),)
    charge = (TubeCommand(p_mw=(-0.2,), q_mvar=(0,)),)
    return StudyInput(
        run_id="smoke-one-bus",
        seed=10001,
        domain=domain,
        terminal=zero,
        tasks=(
            DeadlineTask(
                task_id="t0",
                region="A",
                direction="up",
                released_minute=0,
                deadline_minute=minutes,
                required_mw=0.05,
            ),
        ),
        prefixes=((zero,), (charge,)),
        observations=((forecast,),) * minutes,
        prices_cny_per_mwh=(280,) * minutes,
        settings=StudySettings(
            planning_interval_minutes=1,
            horizon_minutes=3,
            decision_budget_seconds=30,
            evaluation_budget_seconds=30,
            initialization_budget_seconds=30,
        ),
        candidate_source="explicit fixture proposal; not production hierarchy",
    )
