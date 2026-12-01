"""Bind frozen fleet networks and forecasts to local operating rules."""

from dataclasses import replace

from oilfield_energy.modules.resources.contracts import (
    InitialSources,
    MultiDeviceState,
    StartupAssessment,
)
from oilfield_energy.workflows.research_case.api import (
    RegionalOperation,
    simulate_local_regions,
)
from oilfield_energy.workflows.single_execution.contracts import SingleInitialPreview
from .fleet_environment import observed_single_envelope
from .single_fleet_execution import display_forecast, fleet_initial_network
from .single_fleet_input import prepare_interval_profile, profile_load_events


def prepare_local_region(profile, region, sampling, *, cluster):
    _, ports, identity = prepare_interval_profile(profile.study, profile.region)
    domain = ports.domain
    operation = RegionalOperation(
        profile.study,
        domain.network,
        domain.devices,
        display_forecast(profile, domain.network.buses),
        profile.execution_events,
        region if cluster else None,
        sampling,
        branch_ids=identity.branch_ids,
    )
    return operation, domain, identity


def local_initial_preview(profile, region, revision, sampling, *, cluster):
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


def run_local_operation(profiles, sampling, events, import_limit, pf_limit, progress):
    members = {}
    networks = {}
    for name, profile in profiles:
        study = profile_load_events(profile.study, name, events)
        member, domain, identity = prepare_local_region(
            replace(profile, study=study), name, sampling, cluster=len(profiles) > 1
        )
        members[name] = member
        networks[name] = (domain.network, identity)
    return simulate_local_regions(
        members, sampling, import_limit, pf_limit, progress
    ), networks
