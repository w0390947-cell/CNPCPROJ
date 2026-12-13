"""Independently meter a completed rolling cluster archive at all calibrated terminals."""

import argparse
import json
from hashlib import file_digest, sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import DailyLineMeter, metered_receiving_branches
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain, combine_objectives
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterObjectiveMetrics,
    ClusterSafetyEvidence,
    ClusterSafetyStep,
)
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case, yanan_line_meter_points

from .audit_cluster_native_pcc import audit_native_pcc
from .replay_cluster_ac_bisection import absolute_metering_step


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rolling_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--exchange-seconds", type=int, nargs="+", default=[])
    args = parser.parse_args()
    experiment_sha = sha256(Path(__file__).read_bytes()).hexdigest()
    report_raw = args.rolling_report.read_bytes()
    report = json.loads(report_raw)
    start, stop = report["minutes"]
    archive_meta = report["native_archive"]
    archive = args.rolling_report.with_name(archive_meta["file"])
    with archive.open("rb") as stream:
        archive_sha = file_digest(stream, "sha256").hexdigest()
    header_raw = args.rolling_report.with_suffix(".continuation.json").read_bytes()
    if (
        report["scope"] != "matched_six_area_rolling_windows_with_streamed_native_replay"
        or archive_meta["format"] != "cluster-safety-step-jsonl-gzip"
        or archive_sha != archive_meta["sha256"]
        or report["replayed_minutes"] != stop - start
        or archive_meta["records"] != stop - start
        or sha256(header_raw).hexdigest() != report["continuation_sha256"]
    ):
        raise ValueError("rolling report, continuation and native archive do not agree")
    header = ClusterSafetyEvidence.model_validate_json(header_raw)
    domain = header.domain
    continuation = header.initial_continuation
    frozen, profiles, prepared = prepare_yanan_objective_case(args.catalog, SecondInputPolicy())
    day_minutes = len(prepared.domain.regions[0].forecasts)
    policy = prepared.domain.policy
    recovery_minutes = report.get("loss_recovery_minutes", policy.loss_recovery_minutes)
    if type(recovery_minutes) is not int or not 1 <= recovery_minutes <= 10:
        raise ValueError("invalid declared loss recovery horizon")
    policy = policy.model_copy(update={"loss_recovery_minutes": recovery_minutes})
    if "group_native_ac" in report:
        if type(report["group_native_ac"]) is not bool or not hasattr(policy, "group_native_ac"):
            raise ValueError("invalid native proof policy or incompatible source version")
        policy = policy.model_copy(update={"group_native_ac": report["group_native_ac"]})
    if (
        header.failure or header.steps or continuation is None
        or continuation.context_id != domain.context_id
        or bind_cluster_domain(domain).context_id != domain.context_id
        or domain.policy != policy
        or (domain.import_limit_mw, domain.pf_target) != (prepared.domain.import_limit_mw, prepared.domain.pf_target)
        or report["case_sha256"] != frozen.revision
        or not 0 <= start < stop <= day_minutes
    ):
        raise ValueError("rolling continuation differs from the calibrated scope")

    studies = {name: profile.study for name, profile in profiles.profiles}
    meters: dict[str, DailyLineMeter] = {}
    exchange = {}
    receiving: dict[str, dict[int, float]] = {}
    for region, full, identity in zip(domain.regions, prepared.domain.regions, prepared.identities, strict=True):
        study = studies[region.region]
        lines = yanan_line_meter_points(region.region, study.daily_power_factor_lines)
        if (
            (region.region, region.network, region.devices) != (full.region, full.network, full.devices)
            or region.forecasts != full.forecasts[start : min(stop + 1, day_minutes)]
            or region.required_receiving_branches != metered_receiving_branches(
                region.network, identity.branch_ids, lines
            )
        ):
            raise ValueError(f"rolling topology or receiving points differ for {region.region}")
        options = {}
        if args.exchange_seconds:
            from oilfield_energy.modules.power_flow.api import SampledExchangeMonitor
            channels = [None, *(line.branch_id for line in lines if line.flow_branch_id in identity.branch_ids)]
            exchange[region.region] = {
                channel: tuple(SampledExchangeMonitor(start, stop - start, seconds)
                               for seconds in args.exchange_seconds) for channel in channels
            }
            options["exchange"] = exchange[region.region]
        meters[region.region] = DailyLineMeter(
            lines, region.network, identity.branch_ids, study.start, day_minutes, **options,
        )
        receiving[region.region] = {}

    objectives: list[ClusterObjectiveMetrics] = []
    economic_minutes: list[int] = []

    def meter(step: ClusterSafetyStep) -> None:
        absolute = absolute_metering_step(step, start)
        minute = absolute.minute
        if step.observed != prepared.observe(minute) or (
            tuple(trace.external for trace in absolute.simulation) != prepared.external(minute)
        ):
            raise ValueError(f"rolling observation differs from frozen inputs at minute {minute}")
        if minute == start and tuple(point_box(state) for state in step.before) != continuation.initial:
            raise ValueError("opening device state differs from the retained continuation")
        for region, trace in zip(domain.regions, step.simulation, strict=True):
            actual = trace.feeder_receiving_lower_mw or {}
            lower = receiving[region.region]
            for branch in region.required_receiving_branches:
                if branch not in actual or actual[branch] < 0:
                    raise ValueError(f"{region.region} receiving branch {branch} unproven at minute {minute}")
                lower[branch] = min(lower.get(branch, actual[branch]), actual[branch])
        if step.source == "economic":
            economic_minutes.append(minute)
        objectives.append(meter_cluster_minute(absolute, domain.regions, studies, line_meters=meters))
        if len(objectives) % 60 == 0:
            print(f"Independently metered {len(objectives)}/{stop - start} minutes", flush=True)

    pcc = audit_native_pcc(archive, domain, stop - start, on_step=meter)
    measured = combine_objectives(objectives)
    published_receiving = {
        region: {int(branch): value for branch, value in lower.items()}
        for region, lower in report["receiving_lower_mw_by_region"].items()
    }
    if (
        measured is None
        or measured != ClusterObjectiveMetrics.model_validate(report["actual"])
        or economic_minutes != report["economic_minutes"]
        or receiving != published_receiving
    ):
        raise ValueError("independent audit differs from the recorded objectives, adoption or receiving bounds")
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({
            "scope": "calibrated_rolling_network_pcc_and_line_terminal_audit",
            "minutes": [start, stop],
            "metered_minutes": len(objectives),
            "complete_calendar_day": len(objectives) == 1440 and start == 0,
            "case_sha256": frozen.revision,
            "archive_sha256": archive_sha,
            "rolling_report_sha256": sha256(report_raw).hexdigest(),
            "producer_source_sha256": report["source_sha256"],
            "audit_source_sha256": source_digest(),
            "experiment_sha256": experiment_sha,
            "economic_minutes": economic_minutes,
            "objective_metrics": measured.model_dump(mode="json"),
            "sampled_exchange_import_positive": {
                region: {("aggregate_pcc" if channel is None else channel):
                         [m.result().model_dump() for m in monitors] for channel, monitors in groups.items()}
                for region, groups in exchange.items()
            },
            "receiving_lower_mw_by_region": receiving,
            "regional_line_metering": {
                region: value.result().model_dump(mode="json") for region, value in meters.items()
            },
            **pcc,
        }, stream, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
