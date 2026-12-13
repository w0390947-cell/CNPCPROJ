"""Measure grouped native AC enclosures on an archived clustered trajectory."""

import argparse
import json
from gzip import open as gzip_open
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.contracts import (
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
)
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    certify_joint_pcc,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterRegionDomain,
    ClusterSafetyDomain,
    ClusterSafetyStep,
)
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .cluster_native_ac import NodalPoint, enclose_native_demands, native_demand_path
from .replay_cluster_bridge import scoped_domain


def _region_trajectory(
    region: ClusterRegionDomain, step: ClusterSafetyStep, i: int
) -> tuple[NodalPoint, ...]:
    trace = step.simulation[i]
    external = trace.external
    if external is None:
        raise ValueError("replay requires recorded native inputs")
    return native_demand_path(region, trace.device, external).continuous


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--case", default="adaptive", help="case name in a scoped bridge archive")
    parser.add_argument("--offset-minutes", type=int, default=0)
    parser.add_argument("--minutes", type=int, default=2)
    parser.add_argument("--widths", nargs="+", type=int, default=(1, 5, 15, 30))
    args = parser.parse_args()
    widths: tuple[int, ...] = tuple(args.widths)
    offset: int = args.offset_minutes
    count: int = args.minutes
    if count <= 0 or offset < 0 or any(width <= 0 or 60 % width for width in widths):
        parser.error("choose a nonnegative offset, positive minutes and widths that divide 60")

    experiment_digest = sha256(Path(__file__).read_bytes()).hexdigest()
    trajectory_digest = sha256(
        Path(__file__).with_name("cluster_native_ac.py").read_bytes()
    ).hexdigest()
    report_path: Path = args.archive_report
    report_raw = report_path.read_bytes()
    report = json.loads(report_raw)
    cases = report.get("cases")
    if cases is not None:
        selected = cases[args.case]
        archive = selected["native_step_archive"]
        expected_minutes: int = archive["records"]
        plan_raw = report_path.with_name(selected["scoped_plan_file"]).read_bytes()
        if sha256(plan_raw).hexdigest() != selected["scoped_plan_sha256"]:
            raise ValueError(
                "scoped network and continuation digest differs from the archive report"
            )
        domain = ClusterSafetyDomain.model_validate(json.loads(plan_raw)["domain"])
        if domain.context_id != report["scope_context_id"]:
            raise ValueError("scoped archive does not bind its recorded network context")
        original_start: int = report["window"][0]
    else:
        archive = report["native_step_archive"]
        expected_minutes = report["verified_and_metered_minutes"]
        frozen, _, prepared = prepare_yanan_objective_case(
            args.catalog, SecondInputPolicy(step_seconds=1)
        )
        source = bind_cluster_domain(prepared.domain)
        domain = (
            source
            if report["requested_minutes"] == report["day_minutes"]
            else scoped_domain(
                source,
                0,
                report["requested_minutes"],
                tuple(point_box(region.initial) for region in source.regions),
            )
        )
        if (
            domain.context_id != report["context_id"]
            or frozen.revision != report["original_case_sha256"]
        ):
            raise ValueError("archive does not belong to the calibrated network and input context")
        original_start = 0

    location = report_path.with_name(archive["file"])
    archive_digest = sha256()
    with location.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            archive_digest.update(block)
    actual_sha = archive_digest.hexdigest()
    if actual_sha != archive["sha256"] or offset + count > expected_minutes:
        raise ValueError("insufficient archived coverage or incorrect archive digest")
    trajectories: list[tuple[tuple[NodalPoint, ...], ...]] = []
    with gzip_open(location, "rb") as stream:
        for _ in range(offset):
            if not stream.readline():
                raise ValueError("native archive is shorter than its declared window")
        for minute in range(offset, offset + count):
            step = ClusterSafetyStep.model_validate_json(stream.readline())
            if (
                step.minute != minute
                or step.external_continuation != "certified"
                or len(step.simulation) != len(domain.regions)
                or any(trace.context_id != domain.context_id for trace in step.simulation)
            ):
                raise ValueError("archive lacks consecutive certified native steps")
            trajectories.append(
                tuple(_region_trajectory(r, step, i) for i, r in enumerate(domain.regions))
            )

    results: list[dict[str, object]] = []
    for width in widths:
        started = perf_counter()
        failed: list[tuple[int, int, str]] = []
        certificate_digest = sha256()
        for minute, points in enumerate(trajectories, start=original_start + offset):
            for start in range(0, 60, width):
                end = start + width + 1
                enclosures = tuple(
                    enclose_native_demands(region.network, rows[start:end])
                    for region, rows in zip(domain.regions, points, strict=True)
                )
                for region, enclosure in zip(domain.regions, enclosures, strict=True):
                    certificate_digest.update(enclosure.model_dump_json().encode("utf-8") + b"\n")
                    if not enclosure.certified:
                        failed.append((minute, start, f"{region.region}: {enclosure.reason}"))
                if any(
                    not box.certified or box.pcc_p_mw is None or box.pcc_q_mvar is None
                    for box in enclosures
                ):
                    continue
                p_axes = tuple(box.pcc_p_mw for box in enclosures if box.pcc_p_mw is not None)
                q_axes = tuple(box.pcc_q_mvar for box in enclosures if box.pcc_q_mvar is not None)
                try:
                    certify_joint_pcc(
                        p_axes, q_axes, domain.import_limit_mw, domain.pf_target, minute
                    )
                except (NetworkEnvelopeFailure, PowerFactorEnvelopeFailure) as error:
                    failed.append((minute, start, str(error)))
        elapsed = perf_counter() - started
        result: dict[str, object] = {
            "width_seconds": width,
            "ac_enclosures": len(trajectories) * (60 // width) * len(domain.regions),
            "elapsed_seconds": elapsed,
            "regional_certificates_sha256": certificate_digest.hexdigest(),
            "failures": failed,
        }
        results.append(result)
        print(f"{width}s groups: {len(failed)} failures in {elapsed:.2f}s", flush=True)

    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            {
                "scope": "grouped_interval_ac_benchmark_on_recorded_native_path",
                "archive_sha256": actual_sha,
                "report_sha256": sha256(report_raw).hexdigest(),
                "context_id": domain.context_id,
                "code_sha256": source_digest(),
                "runtime_versions": research_runtime(),
                "experiment_sha256": experiment_digest,
                "trajectory_sha256": trajectory_digest,
                "first_minute": original_start + offset,
                "minutes": count,
                "results": results,
            },
            stream,
            indent=2,
            allow_nan=False,
        )


if __name__ == "__main__":
    main()
