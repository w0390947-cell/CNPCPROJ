"""Map saved regional profiles and declared disturbances into a joint run."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Literal

from oilfield_energy.kernel.observability import ExecutionObserver
from oilfield_energy.modules.control.contracts import PlantInputs
from oilfield_energy.modules.dispatch.contracts import (
    ClusterIntervalObjective,
    ComputationQualityPolicy,
)
from oilfield_energy.modules.dispatch.scip import solve_distributed_cluster_intervals
from oilfield_energy.modules.power_flow.api import (
    DailyPowerFactorLine,
    metered_receiving_branches,
    station_import_branches,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceState, StartupAssessment
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import (
    ExecutionEvent,
    ExternalCycle,
    ScenarioEvent,
    SecondInputPolicy,
)
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    FleetClusterFeedback,
    FleetClusterWindow,
    bind_cluster_domain,
    certify_cluster_network_boxes,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterEnergyTarget,
    ClusterForecast,
    ClusterRegionDomain,
    ClusterSafetyDomain,
    ClusterSafetyEvidence,
    ClusterSafetyPolicy,
    ClusterSafetyStep,
)
from oilfield_energy.workflows.research_case.contracts_fleet import FleetNetworkObjective
from oilfield_energy.workflows.simulation.prepared_fleet import (
    ClusterFleetProfile as ClusterFleetProfile,
)
from oilfield_energy.workflows.simulation.prepared_fleet import (
    FleetProfile,
    fleet_rolling_limit,
)
from oilfield_energy.workflows.single_execution.contracts import SingleInitialPreview

from .cluster_finite_plan import build_cluster_finite_backup
from .cluster_fleet import run_cluster_fleet_feedback
from .fleet_environment import (
    firm_interval_inputs,
    fleet_start_state,
    forecast_minutes,
    single_envelope,
)
from .fleet_startup import StartupRegion, resolve_startup, startup_kind
from .single_fleet_execution import display_forecast, fleet_initial_network
from .single_fleet_input import (
    FleetNetworkIdentity,
    prepare_interval_profile,
    profile_load_events,
)
from .single_interval import IntervalNumericalPorts


@dataclass(frozen=True)
class PreparedClusterStart:
    """Synchronized regional inputs for planning and optional closed-loop execution."""

    domain: ClusterSafetyDomain
    ports: tuple[IntervalNumericalPorts, ...]
    observe: Callable[[int], tuple[ClusterForecast, ...]]
    external: Callable[[int], tuple[ExternalCycle, ...]]
    identities: tuple[FleetNetworkIdentity, ...]
    controller: ClusterSafetyController | None
    continuation_failure: str


def _backup_energy_targets(
    ports: tuple[IntervalNumericalPorts, ...],
) -> tuple[ClusterEnergyTarget, ...]:
    targets: list[ClusterEnergyTarget] = []
    for port in ports:
        end = len(port.domain.forecasts)
        for row in port.inputs.storage_checkpoints:
            targets.append(
                ClusterEnergyTarget(
                    region=port.region,
                    device_id=row.storage_id,
                    minute=row.minute,
                    low_mwh=row.low_mwh,
                    high_mwh=row.high_mwh,
                )
            )
        for storage in port.inputs.storage:
            bounds = storage.terminal_bounds(port.inputs.terminal_energy_tolerance_mwh)
            if bounds is not None:
                targets.append(
                    ClusterEnergyTarget(
                        region=port.region,
                        device_id=storage.id,
                        minute=end,
                        low_mwh=bounds[0],
                        high_mwh=bounds[1],
                    )
                )
    return tuple(targets)


def prepare_cluster_start(
    profiles: tuple[tuple[str, FleetProfile], ...],
    *,
    import_limit_mw: float,
    min_power_factor: float,
    storage_enabled: bool,
    solver_seconds: float,
    external_policy: SecondInputPolicy,
    startup_generation_fraction: float | None = None,
    events: tuple[ScenarioEvent, ...] = (),
    prepare_execution: bool = False,
    backup_mode: Literal["invariant", "finite_study"] = "invariant",
    network_objective: FleetNetworkObjective | None = None,
    station_imports: Mapping[str, tuple[DailyPowerFactorLine, ...]] | None = None,
) -> PreparedClusterStart:
    """Use one synchronized simulation clock and independent PCS state per member."""
    if len(profiles) < 2 or len({profile.study.start.isoformat() for _, profile in profiles}) != 1:
        raise ValueError("cluster profiles require multiple regions on one declared start time")
    if startup_generation_fraction is not None and not 0 <= startup_generation_fraction <= 1:
        raise ValueError("cluster startup generation fraction must be between zero and one")
    if station_imports and (
        backup_mode != "finite_study" or not set(station_imports) <= {name for name, _ in profiles}
    ):
        raise ValueError("station imports require identified regions and a finite study")
    recovery_minutes = network_objective.loss_recovery_minutes if network_objective is not None else None
    if recovery_minutes is not None and backup_mode != "finite_study":
        raise ValueError("a loss recovery horizon requires a finite study backup")
    if any(
        event.start_second % external_policy.step_seconds
        or event.end_second % external_policy.step_seconds
        for _, profile in profiles
        for event in profile.execution_events
    ):
        raise ValueError("执行事件边界须与采样网格对齐，请使用 1 秒采样")
    regions: list[ClusterRegionDomain] = []
    ports: list[IntervalNumericalPorts] = []
    plants: list[PlantInputs] = []
    available_by_region: list[dict[str, tuple[float, ...]]] = []
    execution_events: list[tuple[ExecutionEvent, ...]] = []
    identities: list[FleetNetworkIdentity] = []
    for name, profile in profiles:
        profile = replace(profile, study=profile_load_events(profile.study, name, list(events)))
        initial, port, identity = prepare_interval_profile(
            profile.study,
            profile.region,
            time_limit=solver_seconds,
            storage_enabled=storage_enabled,
            energy_events=profile.storage_energy_events,
            cluster_member=True,
        )
        identities.append(identity)
        plant = display_forecast(profile, port.domain.network.buses)
        forecasts = forecast_minutes(port, external_policy)
        devices = port.domain.devices
        controls = firm_interval_inputs(port, forecasts)
        ports.append(replace(port, region=name, inputs=controls))
        lines = profile.study.daily_power_factor_lines
        roots = metered_receiving_branches(port.domain.network, identity.branch_ids, lines) if (
            backup_mode == "finite_study"
        ) else ()
        requested = (station_imports or {}).get(name, ())
        known = {line.branch_id: line for line in lines}
        if any(
            m.branch_id in known and (m.flow_branch_id, m.station_bus) != (
                known[m.branch_id].flow_branch_id, known[m.branch_id].station_bus,
            )
            for m in requested
        ):
            raise ValueError("station import conflicts with declared metering")
        children, parents = station_import_branches(
            port.domain.network, identity.branch_ids, requested,
        ) if requested else ((), ())
        regions.append(
            ClusterRegionDomain(
                region=name,
                devices=devices,
                network=port.domain.network,
                forecasts=forecasts,
                initial=fleet_start_state(initial, devices, forecasts[0].available_mw),
                required_reserve_mw=0,
                recovery_deadline_minute=0,
                required_receiving_branches=tuple(sorted(set(roots) | set(children))),
                required_parent_receiving_branches=parents,
            )
        )
        plants.append(plant)
        available_by_region.append({d.id: d.available_mw for d in port.inputs.renewables})
        execution_events.append(profile.execution_events)

    policy = ClusterSafetyPolicy(
        load_relative_error=external_policy.load_fraction,
        wind_nameplate_error=external_policy.renewable_fraction,
        pv_nameplate_error=external_policy.renewable_fraction,
        initial_condition="case_energy_declared_resources",
        replay_external_excursions=any(execution_events),
        finite_affine_ac=backup_mode == "finite_study",
        group_native_ac=(
            backup_mode == "finite_study" and network_objective is not None
            and network_objective.coordination == "regional_offers"
        ),
        recover_storage_schedule=(
            backup_mode == "finite_study" and network_objective is not None
            and network_objective.coordination == "regional_offers"
            and network_objective.method == "economic_reference_v1"
        ),
        terminal_boundary="study_end" if backup_mode == "finite_study" else "last_declared_envelope_persists",
        source="启动时保留实测和指定值，联合计算各区域其余出力并校核区域与总并网点。",
    )
    if recovery_minutes is not None:
        policy = policy.model_copy(update={"loss_recovery_minutes": recovery_minutes})
    domain = ClusterSafetyDomain(
        device_command_events=tuple(
            event.model_copy(update={"target": name})
            for name, profile in profiles
            for event in profile.device_command_events
        ),
        policy=policy,
        regions=tuple(regions),
        import_limit_mw=import_limit_mw,
        pf_target=min_power_factor,
        context_id="pending",
        energy_targets=_backup_energy_targets(tuple(ports))
        if backup_mode == "finite_study"
        else (),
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
                load_q_mvar=tuple(PowerInterval(low=q, high=q) for q in sample.load_q_mvar),
                available_mw=sample.available_mw,
            )
            for sample in samples
        )

    startup_regions: list[StartupRegion] = []
    for (_, member), port, r, observation in zip(profiles, ports, regions, observe(0), strict=True):
        firm = single_envelope(port.domain, r.forecasts[0])
        member_domain = port.domain.model_copy(update={"forecasts": (firm,)})
        assert isinstance(r.initial, MultiDeviceState)
        startup_regions.append(
            StartupRegion(
                member.study,
                member_domain,
                single_envelope(port.domain, observation),
                r.initial,
                startup_generation_fraction,
            )
        )

    def initial_domain(
        states: tuple[MultiDeviceState, ...],
        checks: tuple[StartupAssessment, ...],
    ) -> ClusterSafetyDomain:
        return domain.model_copy(
            update={
                "regions": tuple(
                    r.model_copy(update={"initial": state, "startup": check})
                    for r, state, check in zip(regions, states, checks, strict=True)
                )
            }
        )

    controller: ClusterSafetyController | None = None
    opening_domain: ClusterSafetyDomain | None = None
    continuation_failure = ""

    def check_candidate(
        states: tuple[MultiDeviceState, ...],
        checks: tuple[StartupAssessment, ...],
    ) -> None:
        nonlocal controller, opening_domain, continuation_failure
        candidate = initial_domain(states, checks)
        # The opening point belongs to both the actual observation and the
        # first disturbance envelope. A clamped command still starts here.
        certify_cluster_network_boxes(candidate, tuple(point_box(state) for state in states), 0)
        if opening_domain is None:
            opening_domain = candidate
        if prepare_execution:
            try:
                controller = ClusterSafetyController(
                    candidate,
                    build_finite_backup=(
                        lambda bound: build_cluster_finite_backup(
                            bound, tuple(ports), solver_seconds,
                            regional_objective=(
                                _interval_objective(network_objective)
                                if network_objective is not None and network_objective.coordination == "regional_offers"
                                else None
                            ),
                        )
                    )
                    if backup_mode == "finite_study"
                    else None,
                )
            except ValueError as error:
                continuation_failure = str(error)
                raise

    states, checks = resolve_startup(
        tuple(startup_regions),
        solver_seconds,
        (import_limit_mw, min_power_factor),
        check_candidate=check_candidate,
    )
    prepared_domain = (
        controller.domain
        if controller is not None
        else opening_domain or initial_domain(states, checks)
    )
    return PreparedClusterStart(
        prepared_domain,
        tuple(ports),
        observe,
        external,
        tuple(identities),
        controller,
        continuation_failure,
    )


def preview_cluster_member(
    profile: ClusterFleetProfile,
    region: str,
    *,
    storage_enabled: bool,
    solver_seconds: float,
    external_policy: SecondInputPolicy,
    events: tuple[ScenarioEvent, ...],
) -> SingleInitialPreview:
    prepared = prepare_cluster_start(
        profile.profiles,
        import_limit_mw=profile.import_limit_mw,
        min_power_factor=profile.min_power_factor,
        storage_enabled=storage_enabled,
        solver_seconds=solver_seconds,
        external_policy=external_policy,
        startup_generation_fraction=profile.startup_generation_fraction,
        events=events,
        backup_mode=profile.backup_mode,
        network_objective=profile.network_objective,
    )
    index = next(i for i, member in enumerate(prepared.domain.regions) if member.region == region)
    member, local = prepared.domain.regions[index], prepared.ports[index].domain
    assert member.startup is not None
    return SingleInitialPreview(
        revision=profile.revision,
        region=region,
        initialization=startup_kind(member.startup),
        initial=member.initial,
        network=local.network,
        devices=local.devices,
        initial_network=fleet_initial_network(
            profile.profiles[index][1],
            prepared.identities[index],
            local,
            member.initial,
            single_envelope(local, prepared.observe(0)[index]),
            member.startup,
        ),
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
    backup_mode: Literal["invariant", "finite_study"] = "invariant",
    network_objective: FleetNetworkObjective | None = None,
) -> FleetClusterFeedback:
    prepared = prepare_cluster_start(
        profiles,
        import_limit_mw=import_limit_mw,
        min_power_factor=min_power_factor,
        storage_enabled=storage_enabled,
        solver_seconds=solver_seconds,
        external_policy=external_policy,
        startup_generation_fraction=startup_generation_fraction,
        events=events,
        prepare_execution=True,
        backup_mode=backup_mode,
        network_objective=network_objective,
    )
    domain = prepared.domain
    if on_initial is not None:
        on_initial(domain if prepared.controller is not None else bind_cluster_domain(domain))
    regions = domain.regions
    checks = tuple(r.startup for r in regions if r.startup is not None)
    if any(not c.certified for c in checks):
        failure = "；".join(
            f"{r.region} {c.reason}"
            for r, c in zip(regions, checks, strict=True)
            if not c.certified
        )
        return FleetClusterFeedback(
            (), ClusterSafetyEvidence(domain=bind_cluster_domain(domain), failure=failure)
        )
    if prepared.controller is None:
        return FleetClusterFeedback(
            (),
            ClusterSafetyEvidence(
                domain=bind_cluster_domain(domain),
                failure=prepared.continuation_failure,
            ),
        )

    return run_cluster_fleet_feedback(
        domain,
        prepared.ports,
        solver_seconds=solver_seconds,
        observe=prepared.observe,
        external=prepared.external,
        on_window=on_window,
        on_step=on_step,
        rolling_horizon_intervals=fleet_rolling_limit(profiles, network_objective),
        quality_policy=quality_policy,
        trace=trace,
        controller=prepared.controller,
        objective=_interval_objective(network_objective),
        solver=(
            solve_distributed_cluster_intervals
            if network_objective is not None and network_objective.coordination == "regional_offers"
            else None
        ),
    )


def _interval_objective(config: FleetNetworkObjective | None) -> ClusterIntervalObjective | None:
    if config is None:
        return None
    if config.method == "economic_reference_v1":
        return ClusterIntervalObjective("cost")
    return ClusterIntervalObjective("loss", config.voltage_budget_pu2)
