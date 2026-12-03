"""Bind frozen fleet networks and forecasts to local operating rules."""

from dataclasses import replace

from oilfield_energy.modules.power_flow.api import DailyLineMeter, ExecutionNetworkMonitor
from oilfield_energy.modules.power_flow.contracts import (
    EXECUTION_CHECKS, ExecutionNetworkAssessment, ExecutionNetworkCheck,
    ExecutionNetworkFinding, ExecutionNetworkStop,
)

from oilfield_energy.modules.resources.contracts import (
    InitialSources,
    MultiDeviceState,
    StartupAssessment,
)
from oilfield_energy.workflows.research_case.api import (
    RegionalOperation,
    simulate_local_regions,
)
from oilfield_energy.workflows.research_case.contracts import OperatingEvidence
from oilfield_energy.workflows.single_execution.api import execution_bill
from oilfield_energy.workflows.single_execution.contracts import ExecutionBill, ExecutionCharges, SingleInitialPreview
from .fleet_environment import observed_single_envelope
from .single_fleet_execution import display_forecast, fleet_initial_network
from .single_fleet_input import prepare_interval_profile, profile_load_events


def local_execution_bill(evidence: OperatingEvidence, comparison_inputs: str | None = None) -> ExecutionBill:
    (rows,) = evidence.regions.values()
    charges = (
        ExecutionCharges(purchased_mwh=row.purchased_mwh, purchase_cost_cny=row.purchase_cost_cny,
                         throughput_cost_cny=row.throughput_cost_cny)
        for row in rows
    )
    return execution_bill(evidence.requested_minutes, len(rows), charges, comparison_inputs=comparison_inputs)


def archived_local_network_assessment(evidence: OperatingEvidence) -> ExecutionNetworkAssessment:
    (rows,) = evidence.regions.values()
    labels = {"voltage": "母线电压", "branch_capacity": "支路容量", "power_factor": "功率因数"}
    checks = []
    for kind in EXECUTION_CHECKS:
        label = labels.get(kind)
        matches = [i for i, row in enumerate(rows) if label in row.violations] if label else []
        checks.append(ExecutionNetworkCheck(
            kind=kind, assessed_minutes=len(rows) if label else 0,
            violation_minutes=len(matches),
            first=ExecutionNetworkFinding(minute=matches[0]) if matches else None,
        ))
    stop = ExecutionNetworkStop(
        stage="execution", at=ExecutionNetworkFinding(minute=len(rows), reason=evidence.failure),
    ) if evidence.failure else None
    return ExecutionNetworkAssessment(
        basis="archived_summary", requested_minutes=evidence.requested_minutes,
        completed_minutes=len(rows), sample_seconds=evidence.sample_seconds,
        checks=tuple(checks), stop=stop,
    )


def prepare_local_region(profile, region, sampling, *, cluster, monitor_execution=False):
    _, ports, identity = prepare_interval_profile(profile.study, profile.region, cluster_member=cluster)
    domain = ports.domain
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
