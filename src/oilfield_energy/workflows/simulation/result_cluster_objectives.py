"""Assemble objective evidence from the reference and executed AC sample points."""

from collections.abc import Mapping

from oilfield_energy.modules.power_flow.api import DailyLineMeter
from oilfield_energy.modules.power_flow.contracts import ACPointObservation
from oilfield_energy.workflows.cluster_execution.api import (
    FleetClusterFeedback,
    combine_objectives,
    observe_objectives,
    summarize_objectives,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterObjectiveMetrics,
    ClusterObjectiveReport,
    ClusterRegionDomain,
    ClusterSafetyStep,
    NetworkObjectivePoint,
)
from oilfield_energy.workflows.research_case.contracts_fleet import (
    FleetNetworkObjective,
    SingleFleetProfile,
)


def meter_cluster_minute(
    step: ClusterSafetyStep,
    regions: tuple[ClusterRegionDomain, ...],
    studies: Mapping[str, SingleFleetProfile],
    *,
    line_meters: Mapping[str, DailyLineMeter] | None = None,
) -> ClusterObjectiveMetrics:
    """Meter one absolute minute of synchronized AC points and update supplied meters.

    External samples and device states must have matching clocks and axes.
    Active and reactive power use MW and Mvar, weighted by the sample duration
    when accumulated as energy. Supplied line meters are updated in place.
    """
    samples: list[tuple[NetworkObjectivePoint, float, float, float]] = []
    for region, trace in zip(regions, step.simulation, strict=True):
        external = trace.external
        device = trace.device
        if (
            external is None
            or trace.start_seconds != step.minute * 60
            or device.duration_seconds != 60
            or external.start_second != trace.start_seconds
            or external.bus_ids != region.network.buses
            or external.resource_ids != tuple(r.resource_id for r in region.devices.resources)
        ):
            raise ValueError("缺少完整的设备和外部输入采样。")
        study = studies[region.region]
        meter = line_meters.get(region.region) if line_meters is not None else None
        observed_points: list[tuple[ACPointObservation, float]] = []
        hours = external.policy.step_seconds / 3600

        def record_flow(point: ACPointObservation) -> None:
            observed_points.append((point, hours))

        for index, (left, right, load) in enumerate(
            zip(
                device.samples[:-1],
                device.samples[1:],
                external.samples[:-1],
                strict=True,
            )
        ):
            if (
                left.elapsed_seconds != index * external.policy.step_seconds
                or right.elapsed_seconds - left.elapsed_seconds != external.policy.step_seconds
            ):
                raise ValueError("设备采样和外部输入采样的时点不一致。")
            point = observe_objectives(
                region.network,
                region.devices,
                load.load_p_mw,
                load.load_q_mvar,
                left.state.p_mw,
                left.state.q_mvar,
                record_flow=record_flow if meter is not None else None,
            )
            samples.append(
                (
                    point,
                    hours,
                    study.purchase_price[step.minute // study.step_minutes],
                    study.storage_throughput_cny_per_mwh,
                )
            )
        if meter is not None:
            meter.record(step.minute, observed_points)
    return summarize_objectives(samples)


def report_cluster_objectives(
    policy: FleetNetworkObjective,
    feedback: FleetClusterFeedback,
    studies: Mapping[str, SingleFleetProfile],
) -> ClusterObjectiveReport:
    safety = feedback.safety
    requested_minutes = len(safety.domain.regions[0].forecasts)
    initial = feedback.windows[0].regions if feedback.windows else ()
    metered: list[ClusterObjectiveMetrics] = []
    reason = ""
    for step in safety.steps:
        try:
            metered.append(meter_cluster_minute(step, safety.domain.regions, studies))
        except (ValueError, ArithmeticError) as error:
            reason = f"第 {step.minute} 分钟计量中断。{error}"
            break
    if not reason and len(metered) < requested_minutes:
        reason = safety.failure or "当前运行仅有部分分钟的采样记录。"
    return ClusterObjectiveReport(
        method=policy.method,
        source=policy.source,
        voltage_budget_pu2=policy.voltage_budget_pu2,
        reference=initial[0].joint_network_objectives if initial else None,
        sampled=combine_objectives(metered),
        metered_minutes=len(metered),
        requested_minutes=requested_minutes,
        backup_minutes=sum(step.source == "backup" for step in safety.steps),
        adopted_minutes=sum(step.source == "economic" for step in safety.steps),
        checked_windows=len(feedback.windows),
        accepted_windows=sum(bool(window.regions) for window in feedback.windows),
        metering_detail=reason,
    )
