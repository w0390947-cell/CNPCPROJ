"""Execute the joined cluster commands through the finite safety controller."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.modules.power_flow.api import DailyLineMeter, metered_receiving_branches
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    NetworkCertificateCache,
    bind_cluster_domain,
    certify_cluster_finite_step,
    cluster_finite_continuation,
    combine_objectives,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterObjectiveMetrics,
    JointPathCertificate,
)
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.measure_yanan_cluster_objectives import (
    STARTUP_SOLVER_SECONDS,
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)

from .certify_cluster_day_terminals import load_joined_day
from .cluster_bridge_trace import ClusterBridgeTrace
from .replay_cluster_bridge import (
    ReceivingFeeder,
    mapped_receiving_feeders,
    receiving_lower_mw,
    scoped_domain,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("daylight_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--prefix-minutes", type=int)
    parser.add_argument("--require-metered-receiving", action="store_true")
    args = parser.parse_args()
    native_file = args.output.with_suffix(".native-steps.jsonl.gz")
    for path in (args.output, native_file):
        if path.exists():
            raise FileExistsError(path)

    started = perf_counter()
    experiment_hash = sha256(Path(__file__).read_bytes()).hexdigest()
    sampling = SecondInputPolicy(step_seconds=1)
    frozen, inputs, prepared = prepare_yanan_objective_case(args.catalog, sampling)
    source = bind_cluster_domain(prepared.domain)
    joined = load_joined_day(args.archive, args.daylight_report, source, frozen.revision)
    studies = {name: profile.study for name, profile in inputs.profiles}
    if args.require_metered_receiving:
        checked_regions = tuple(
            region.model_copy(update={
                "required_receiving_branches": metered_receiving_branches(
                    region.network, identity.branch_ids,
                    yanan_line_meter_points(region.region, studies[region.region].daily_power_factor_lines),
                ),
            })
            for region, identity in zip(source.regions, prepared.identities, strict=True)
        )
        if any(not region.required_receiving_branches for region in checked_regions):
            raise ValueError("every region needs an identified receiving terminal for this replay")
        source = bind_cluster_domain(source.model_copy(update={"regions": checked_regions}))
    day_minutes = len(joined.commands)
    limit: int = day_minutes if args.prefix_minutes is None else args.prefix_minutes
    if not 0 < limit <= day_minutes:
        parser.error("requested replay is outside the joined day")
    opening = tuple(point_box(region.initial) for region in source.regions)
    domain = source if limit == day_minutes else scoped_domain(source, 0, limit, opening)
    commands = joined.commands[: len(domain.regions[0].forecasts)]
    current = tuple(point_box(region.initial) for region in domain.regions)
    initial = current
    steps: list[JointPathCertificate] = []
    certificates = sha256()
    network_check = NetworkCertificateCache(domain)
    for minute, command in enumerate(commands):
        proof = certify_cluster_finite_step(
            domain, current, command, minute, network_verifier=network_check
        )
        current = proof.endpoints
        steps.append(proof)
        certificates.update(proof.model_dump_json().encode("utf-8"))
        if (minute + 1) % 120 == 0:
            print(f"Certified {minute + 1}/{len(commands)} minutes", flush=True)
    plan = cluster_finite_continuation(domain, 0, initial, commands, tuple(steps))
    del steps, network_check
    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: plan)

    meters: dict[str, DailyLineMeter] = {}
    regions = domain.regions
    feeders: dict[str, dict[str, ReceivingFeeder]] = {}
    for region, identity in zip(regions, prepared.identities, strict=True):
        study = studies[region.region]
        lines = yanan_line_meter_points(region.region, study.daily_power_factor_lines)
        meters[region.region] = DailyLineMeter(
            lines, region.network, identity.branch_ids, study.start, day_minutes
        )
        feeders[region.region] = mapped_receiving_feeders(
            region.network,
            tuple(row.bus for row in region.devices.resources),
            identity.branch_ids,
            lines,
        )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    archive = ClusterBridgeTrace(native_file)
    measured: list[ClusterObjectiveMetrics] = []
    receiving_minimum: dict[str, dict[str, float]] = {region.region: {} for region in regions}
    intervals = {region.region: 0 for region in regions}
    forecast_excursions: list[int] = []
    changed_command_minutes: list[int] = []
    failure: dict[str, int | str] | None = None
    for minute in range(limit):
        try:
            step = controller.advance(
                prepared.observe(minute), None, external=prepared.external(minute)
            )
            archive.append(step)
            del controller.steps[:-1]
            if controller.failure:
                raise ValueError(controller.failure)
            metrics = meter_cluster_minute(step, regions, studies, line_meters=meters)
        except (ValueError, ArithmeticError) as error:
            failure = {"minute": minute, "reason": str(error)}
            break
        measured.append(metrics)
        if step.forecast_excursion:
            forecast_excursions.append(minute)
        if step.commands != commands[minute]:
            changed_command_minutes.append(minute)
        for region, trace in zip(regions, step.simulation, strict=True):
            name = region.region
            intervals[name] += sum(trace.interval_certified)
            bounds = receiving_minimum[name]
            for line, value in receiving_lower_mw(trace, feeders[name]).items():
                bounds[line] = min(bounds.get(line, value), value)
        if (minute + 1) % 30 == 0:
            print(f"Executed {minute + 1}/{limit} minutes", flush=True)

    objectives = combine_objectives(measured)
    report = {
        "scope": "joined_frozen_day_finite_native_second_controller_replay",
        "original_case_sha256": frozen.revision,
        "original_proof_sha256": joined.original_proof_sha256,
        "daylight_plan_sha256": joined.daylight_plan_sha256,
        "daylight_report_sha256": joined.daylight_report_sha256,
        "daylight_window": joined.daylight_window,
        "context_id": domain.context_id,
        **({"required_receiving_branch_indices_by_region": {
            region.region: region.required_receiving_branches for region in regions
        }} if args.require_metered_receiving else {}),
        "forecast_certificates_sha256": certificates.hexdigest(),
        "code_sha256": frozen.code_sha256,
        "experiment_sha256": experiment_hash,
        "runtime_versions": frozen.runtime_versions,
        "input_policy": {**sampling.model_dump(mode="json"), "step_seconds": sampling.step_seconds},
        "startup_solver_budget_seconds": STARTUP_SOLVER_SECONDS,
        "elapsed_seconds": perf_counter() - started,
        "day_minutes": day_minutes,
        "forecast_minutes": len(commands),
        "requested_minutes": limit,
        "verified_and_metered_minutes": len(measured),
        "failure": failure,
        "native_step_archive": archive.manifest(),
        "certified_native_intervals_by_region": intervals,
        "receiving_lower_mw_by_region": receiving_minimum,
        "forecast_excursion_minutes": forecast_excursions,
        "changed_command_minutes": changed_command_minutes,
        "objectives": None if objectives is None else objectives.model_dump(mode="json"),
        "regional_line_metering": {
            region: meter.result().model_dump(mode="json") for region, meter in meters.items()
        },
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"Recorded {len(measured)} verified minutes in {args.output}", flush=True)


if __name__ == "__main__":
    main()
