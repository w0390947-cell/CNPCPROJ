"""Bind frozen fleet networks and forecasts to local operating rules."""

from collections.abc import Callable
from dataclasses import replace

from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    ExecutionNetworkMonitor,
)
from oilfield_energy.modules.power_flow.contracts import (
    ExecutionNetworkFinding,
    ExecutionNetworkStop,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import (
    InitialSources,
    MultiDeviceModel,
    MultiDeviceState,
    StartupAssessment,
)
from oilfield_energy.modules.studies.contracts import ScenarioEvent, SecondInputPolicy
from oilfield_energy.workflows.research_case.api import (
    RegionalOperation,
    simulate_local_regions,
)
from oilfield_energy.workflows.simulation.application_local import LocalOperationOutcome
from oilfield_energy.workflows.simulation.prepared_fleet import FleetNetworkIdentity, FleetProfile
from oilfield_energy.workflows.single_execution.contracts import SingleInitialPreview, UnifiedDomain

from .fleet_environment import observed_single_envelope
from .single_fleet_execution import display_forecast, fleet_initial_network
from .single_fleet_input import prepare_interval_profile, profile_load_events


def prepare_local_region(
    profile: FleetProfile,
    region: str,
    sampling: SecondInputPolicy,
    *,
    cluster: bool,
    monitor_execution: bool = False,
) -> tuple[RegionalOperation, UnifiedDomain, FleetNetworkIdentity]:
    _, ports, identity = prepare_interval_profile(profile.study, profile.region, cluster_member=cluster)
    domain = ports.domain
    if not isinstance(domain.devices, MultiDeviceModel):
        raise ValueError("local fleet operation requires the declared fleet device model")
    study = profile.study
    meter = (
        DailyLineMeter(study.daily_power_factor_lines, domain.network, identity.branch_ids,
                      study.start, study.periods * study.step_minutes)
        if study.daily_power_factor_lines and not cluster else None
    )
    operation = RegionalOperation(
        profile.study,
        domain.network,
        domain.devices,
        display_forecast(profile, domain.network.buses),
        profile.execution_events,
        region if cluster else None,
        sampling,
        branch_ids=identity.branch_ids,
        line_meter=meter,
        network_monitor=ExecutionNetworkMonitor(
            domain.network, identity.branch_ids, sample_seconds=sampling.step_seconds,
            power_factor_warning=0.9 if meter else study.min_power_factor,
        ) if monitor_execution and not cluster else None,
    )
    return operation, domain, identity


def local_initial_preview(
    profile: FleetProfile,
    region: str,
    revision: str,
    sampling: SecondInputPolicy,
    *,
    cluster: bool,
) -> SingleInitialPreview:
    member, domain, identity = prepare_local_region(
        profile, region, sampling, cluster=cluster
    )
    first = member.external(0).samples[0]
    _, ps, qs, _, _ = member.operating_point(first, member.storage_targets(0))
    state = MultiDeviceState(
        p_mw=tuple(ps), q_mvar=tuple(qs), storage_energy_mwh=member.energy
    )
    observation = observed_single_envelope(domain, first)
    initial = fleet_initial_network(profile, identity, domain, state, observation)
    certificate = initial.certificate
    startup = StartupAssessment(
        proposal_method="local_operating_rules",
        certified=certificate.certified,
        pcc_mw=certificate.pcc_p_mw,
        pcc_mvar=certificate.pcc_q_mvar,
        reason="按现行运行规则计算本区域起始出力。" + certificate.reason,
        sources={
            d.resource_id: InitialSources(
                p_mw="computed" if d.kind in ("pv", "wind") else "specified",
                q_mvar="computed" if row.initial_q or getattr(row, "power_factor_control", None) else "specified",
            )
            for d, row in zip(member.devices, member.rows, strict=True)
        },
    )
    return SingleInitialPreview(
        revision=revision,
        region=region,
        initialization="mixed_state",
        initial=state,
        network=domain.network,
        devices=domain.devices,
        initial_network=initial.model_copy(update={"startup": startup}),
    )


def run_local_operation(
    profiles: tuple[tuple[str, FleetProfile], ...],
    sampling: SecondInputPolicy,
    events: list[ScenarioEvent],
    import_limit: float,
    pf_limit: float,
    progress: Callable[[int], None],
) -> LocalOperationOutcome:
    members: dict[str, RegionalOperation] = {}
    networks: dict[str, tuple[RadialEnvelope, FleetNetworkIdentity]] = {}
    for name, profile in profiles:
        study = profile_load_events(profile.study, name, events)
        member, domain, identity = prepare_local_region(
            replace(profile, study=study), name, sampling, cluster=len(profiles) > 1, monitor_execution=True,
        )
        members[name] = member
        networks[name] = (domain.network, identity)
    evidence = simulate_local_regions(
        members, sampling, import_limit, pf_limit, progress
    )
    member = next(iter(members.values())) if len(members) == 1 else None
    meter = member.line_meter if member else None
    monitor = member.network_monitor if member else None
    safety = None
    if monitor:
        (rows,) = evidence.regions.values()
        stop = None
        if evidence.failure:
            first = monitor.missing.get(len(rows))
            finding = ExecutionNetworkFinding(
                minute=len(rows), sample_second=first.sample_second if first else None,
                reason=evidence.failure,
            )
            if first is None and len(rows) not in monitor.complete:
                monitor.record_gap(finding)
            stop = ExecutionNetworkStop(stage="execution", at=finding)
        safety = monitor.result(evidence.requested_minutes, len(rows), stop)
    return evidence, networks, meter.result() if meter is not None else None, safety
