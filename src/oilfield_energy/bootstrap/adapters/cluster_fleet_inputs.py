"""Map saved regional profiles and declared disturbances into a joint run."""

from dataclasses import dataclass, replace
from collections.abc import Callable
from functools import lru_cache

from oilfield_energy.kernel.observability import ExecutionObserver
from oilfield_energy.modules.dispatch.contracts import ComputationQualityPolicy
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import (
    ExternalCycle,
    ScenarioEvent,
    SecondInputPolicy,
)
from oilfield_energy.workflows.cluster_execution.api import (
    FleetClusterFeedback,
    FleetClusterWindow,
    bind_cluster_domain,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterForecast,
    ClusterRegionDomain,
    ClusterSafetyDomain,
    ClusterSafetyEvidence,
    ClusterSafetyPolicy,
    ClusterSafetyStep,
)

from oilfield_energy.workflows.single_execution.contracts import SingleInitialPreview

from .cluster_fleet import run_cluster_fleet_feedback
from .fleet_environment import firm_interval_inputs, fleet_start_state, forecast_minutes, single_envelope
from .fleet_startup import StartupRegion, resolve_startup, startup_kind
from .single_fleet_execution import display_forecast, fleet_initial_network
from .single_fleet_input import (
    FleetProfile,
    prepare_interval_profile,
    profile_load_events,
)


@dataclass(frozen=True)
class ClusterFleetProfile:
    profiles: tuple[tuple[str, FleetProfile], ...]
    import_limit_mw: float
    min_power_factor: float
    startup_generation_fraction: float | None
    revision: str
    tie_names: tuple[str, ...] = ()

    @property
    def rolling_horizon_intervals(self) -> int | None:
        return _rolling_limit(self.profiles)


def _rolling_limit(profiles: tuple[tuple[str, FleetProfile], ...]) -> int | None:
    return min(
        (limit for _, profile in profiles if (limit := profile.study.rolling_horizon_intervals) is not None),
        default=None,
    )


def _prepare_cluster_start(
    profiles: tuple[tuple[str, FleetProfile], ...],
    *,
    import_limit_mw: float,
    min_power_factor: float,
    storage_enabled: bool,
    solver_seconds: float,
    external_policy: SecondInputPolicy,
    startup_generation_fraction: float | None = None,
    events: tuple[ScenarioEvent, ...] = (),
):
    """Use one synchronized simulation clock and independent PCS state per member."""
    if (
        len(profiles) < 2
        or len({profile.study.start.isoformat() for _, profile in profiles}) != 1
    ):
        raise ValueError(
            "cluster profiles require multiple regions on one declared start time"
        )
    if startup_generation_fraction is not None and not 0 <= startup_generation_fraction <= 1:
        raise ValueError("cluster startup generation fraction must be between zero and one")
    if any(
        event.start_second % external_policy.step_seconds or event.end_second % external_policy.step_seconds
        for _, profile in profiles for event in profile.execution_events
    ):
        raise ValueError("执行事件边界须与采样网格对齐，请使用 1 秒采样")
    regions, ports, plants, available_by_region, execution_events = [], [], [], [], []
    identities = []
    for name, profile in profiles:
        profile = replace(
            profile, study=profile_load_events(profile.study, name, list(events))
        )
        initial, port, identity = prepare_interval_profile(
            profile.study,
            profile.region,
            time_limit=solver_seconds,
            storage_enabled=storage_enabled,
            energy_events=profile.storage_energy_events,
        )
        identities.append(identity)
        plant = display_forecast(profile, port.domain.network.buses)
        forecasts = forecast_minutes(port, external_policy)
        devices = port.domain.devices
        controls = firm_interval_inputs(port, forecasts)
        ports.append(replace(port, region=name, inputs=controls))
        regions.append(
            ClusterRegionDomain(
                region=name,
                devices=devices,
                network=port.domain.network,
                forecasts=forecasts,
                initial=fleet_start_state(initial, devices, forecasts[0].available_mw),
                required_reserve_mw=0,
                recovery_deadline_minute=0,
            )
        )
        plants.append(plant)
        available_by_region.append(
            {d.id: d.available_mw for d in port.inputs.renewables}
        )
        execution_events.append(profile.execution_events)

    domain = ClusterSafetyDomain(
        device_command_events=tuple(
            event.model_copy(update={"target": name})
            for name, profile in profiles for event in profile.device_command_events
        ),
        policy=ClusterSafetyPolicy(
            load_relative_error=external_policy.load_fraction,
            wind_nameplate_error=external_policy.renewable_fraction,
            pv_nameplate_error=external_policy.renewable_fraction,
            initial_condition="case_energy_declared_resources",
            replay_external_excursions=any(execution_events),
            source="启动时保留实测和指定值，联合计算各区域其余出力并校核区域与总并网点。",
        ),
        regions=tuple(regions),
        import_limit_mw=import_limit_mw,
        pf_target=min_power_factor,
        context_id="pending",
    )

    @lru_cache(maxsize=1)
    def external(minute: int) -> tuple[ExternalCycle, ...]:
        return tuple(
            generate_external_cycle(
                plant,
                region.devices,
                region.network.buses,
                minute,
                policy=external_policy,
                availability_by_id=availability,
                execution_events=member_events,
                region=region.region,
            )
            for plant, region, availability, member_events in zip(
                plants, regions, available_by_region, execution_events, strict=True
            )
        )

    def observe(minute: int) -> tuple[ClusterForecast, ...]:
        samples = tuple(cycle.samples[0] for cycle in external(minute))
        return tuple(
            ClusterForecast(
                load_p_mw=tuple(PowerInterval(low=p, high=p) for p in sample.load_p_mw),
                load_q_mvar=tuple(
                    PowerInterval(low=q, high=q) for q in sample.load_q_mvar
                ),
                available_mw=sample.available_mw,
            )
            for sample in samples
        )

    startup_regions = []
    for (_, member), port, r, observation in zip(profiles, ports, regions, observe(0), strict=True):
        firm = single_envelope(port.domain, r.forecasts[0])
        initial_domain = port.domain.model_copy(update={"forecasts": (firm,)})
        startup_regions.append(StartupRegion(
            member.study, initial_domain, single_envelope(port.domain, observation), r.initial,
            startup_generation_fraction,
        ))
    states, checks = resolve_startup(tuple(startup_regions), solver_seconds, (import_limit_mw, min_power_factor))
    domain = domain.model_copy(update={"regions": tuple(
        r.model_copy(update={"initial": state, "startup": check})
        for r, state, check in zip(regions, states, checks, strict=True)
    )})
    return domain, tuple(ports), observe, external, tuple(identities)


def preview_cluster_member(profile: ClusterFleetProfile, region: str, *, storage_enabled: bool,
                           solver_seconds: float, external_policy: SecondInputPolicy,
                           events: tuple[ScenarioEvent, ...]) -> SingleInitialPreview:
    domain, ports, observe, _, identities = _prepare_cluster_start(
        profile.profiles, import_limit_mw=profile.import_limit_mw, min_power_factor=profile.min_power_factor,
        storage_enabled=storage_enabled, solver_seconds=solver_seconds, external_policy=external_policy,
        startup_generation_fraction=profile.startup_generation_fraction, events=events,
    )
    index = next(i for i, member in enumerate(domain.regions) if member.region == region)
    member, local = domain.regions[index], ports[index].domain
    assert member.startup is not None
    return SingleInitialPreview(
        revision=profile.revision, region=region, initialization=startup_kind(member.startup),
        initial=member.initial, network=local.network, devices=local.devices,
        initial_network=fleet_initial_network(profile.profiles[index][1], identities[index], local,
            member.initial, single_envelope(local, observe(0)[index]), member.startup),
    )


def execute_cluster_profiles(
    profiles: tuple[tuple[str, FleetProfile], ...],
    *,
    import_limit_mw: float,
    min_power_factor: float,
    storage_enabled: bool,
    solver_seconds: float,
    external_policy: SecondInputPolicy,
    startup_generation_fraction: float | None = None,
    events: tuple[ScenarioEvent, ...] = (),
    on_initial: Callable[[ClusterSafetyDomain], None] | None = None,
    on_window: Callable[[FleetClusterWindow], None] | None = None,
    on_step: Callable[[ClusterSafetyStep], None] | None = None,
    quality_policy: ComputationQualityPolicy | None = None,
    trace: ExecutionObserver | None = None,
) -> FleetClusterFeedback:
    domain, ports, observe, external, _ = _prepare_cluster_start(
        profiles, import_limit_mw=import_limit_mw, min_power_factor=min_power_factor,
        storage_enabled=storage_enabled, solver_seconds=solver_seconds, external_policy=external_policy,
        startup_generation_fraction=startup_generation_fraction, events=events,
    )
    if on_initial is not None:
        on_initial(bind_cluster_domain(domain))
    regions = domain.regions
    checks = tuple(r.startup for r in regions if r.startup is not None)
    if any(not c.certified for c in checks):
        failure = "；".join(f"{r.region} {c.reason}" for r, c in zip(regions, checks, strict=True) if not c.certified)
        return FleetClusterFeedback((), ClusterSafetyEvidence(domain=bind_cluster_domain(domain), failure=failure))

    return run_cluster_fleet_feedback(
        domain,
        tuple(ports),
        solver_seconds=solver_seconds,
        observe=observe,
        external=external,
        on_window=on_window,
        on_step=on_step,
        rolling_horizon_intervals=_rolling_limit(profiles),
        quality_policy=quality_policy,
        trace=trace,
    )
