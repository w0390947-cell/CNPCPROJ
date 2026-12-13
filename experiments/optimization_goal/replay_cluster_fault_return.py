"""Certify and replay a separate six-region restart from a simulated PV shortfall."""

import argparse
import json
from gzip import compress
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.resources.api import (
    midpoint_state,
    point_box,
    tube_contains,
    tube_hull,
)
from oilfield_energy.modules.resources.contracts import DeviceBox, TubeCommand
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    NetworkCertificateCache,
    bind_cluster_domain,
    certify_cluster_finite_step,
    cluster_continuation_box_at,
    cluster_finite_continuation,
    project_cluster_endpoints,
    verify_cluster_continuation,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterContinuation,
    ClusterSafetyDomain,
    JointPathCertificate,
)
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .cluster_bridge_trace import ClusterBridgeTrace
from .probe_cluster_native_faults import inject_pv_shortfall
from .replay_cluster_bridge import (
    bind_execution_start,
    mapped_receiving_feeders,
    receiving_lower_mw,
    scoped_domain,
)


def forecast_return(
    domain: ClusterSafetyDomain,
    reference: ClusterContinuation,
    initial: tuple[DeviceBox, ...],
    axis: int,
    device: int,
) -> tuple[ClusterContinuation, int | None, list[int]]:
    """Project only the disturbed device while the reference box is out of reach."""
    current = initial
    steps: list[JointPathCertificate] = []
    commands: list[tuple[TubeCommand, ...]] = []
    changed: list[int] = []
    rejoin: int | None = None
    cache = NetworkCertificateCache(domain)
    for local_minute, original in enumerate(reference.commands[1:]):
        minute = local_minute + 1
        target = cluster_continuation_box_at(reference, minute + 1)
        command = original
        if rejoin is None:
            desired = tuple(
                TubeCommand(p_mw=state.p_mw, q_mvar=state.q_mvar)
                for state in map(midpoint_state, target)
            )
            projected = project_cluster_endpoints(
                domain, tuple(map(midpoint_state, current)), local_minute, desired
            )[axis]
            p = list(original[axis].p_mw)
            q = list(original[axis].q_mvar)
            p[device] = projected.p_mw[device]
            q[device] = projected.q_mvar[device]
            local = original[axis].model_copy(
                update={"p_mw": tuple(p), "q_mvar": tuple(q)}
            )
            command = (*original[:axis], local, *original[axis + 1 :])
        proof = certify_cluster_finite_step(
            domain, current, command, local_minute, network_verifier=cache
        )
        current = proof.endpoints
        if command != original:
            changed.append(minute)
        if rejoin is None and all(
            tube_hull(retained, actual) == retained
            for retained, actual in zip(target, current, strict=True)
        ):
            rejoin = minute + 1
        steps.append(proof)
        commands.append(command)
    return (
        cluster_finite_continuation(domain, 0, initial, tuple(commands), tuple(steps)),
        rejoin,
        changed,
    )


def narrow_reference(
    source: ClusterSafetyDomain,
    reference: ClusterContinuation,
    original_start: int,
    start: int,
    stop: int,
) -> tuple[ClusterSafetyDomain, ClusterContinuation]:
    """Keep the original command slice and certify its enclosed opening point."""
    offset = start - original_start
    opening = cluster_continuation_box_at(reference, offset)
    domain = scoped_domain(source, start, stop, opening)
    initial = tuple(point_box(region.initial) for region in domain.regions)
    if any(
        tube_hull(box, point) != box
        for box, point in zip(opening, initial, strict=True)
    ):
        raise ValueError("window opening point is outside the archived state box")
    commands = reference.commands[offset : offset + len(domain.regions[0].forecasts)]
    cache = NetworkCertificateCache(domain)
    current = initial
    steps: list[JointPathCertificate] = []
    for minute, command in enumerate(commands):
        proof = certify_cluster_finite_step(
            domain, current, command, minute, network_verifier=cache
        )
        current = proof.endpoints
        steps.append(proof)
    return domain, cluster_finite_continuation(
        domain, 0, initial, commands, tuple(steps)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--catalog", type=Path, default=Path("artifacts/research-versions")
    )
    parser.add_argument("--case", default="adaptive")
    parser.add_argument("--region", default="SHAJI")
    parser.add_argument(
        "--window",
        type=int,
        nargs=2,
        metavar=("START", "STOP"),
        help="select a shorter absolute-minute window within the archived reference",
    )
    args = parser.parse_args()
    started = perf_counter()
    report_path: Path = args.archive_report
    output: Path = args.output
    proof_path = output.with_suffix(".return-plan.json")
    fault_path = output.with_suffix(".fault.json.gz")
    trace_path = output.with_suffix(".return-steps.jsonl.gz")
    for path in (output, proof_path, fault_path, trace_path):
        if path.exists():
            raise FileExistsError(path)
    report_raw = report_path.read_bytes()
    report = json.loads(report_raw)
    start, stop = report["window"]
    archived_window = [start, stop]
    selected = report["cases"][args.case]
    plan_raw = report_path.with_name(selected["scoped_plan_file"]).read_bytes()
    plan_hash = sha256(plan_raw).hexdigest()
    if plan_hash != selected["scoped_plan_sha256"]:
        raise ValueError("scoped plan digest differs from the report")
    archive = json.loads(plan_raw)
    archived_domain = ClusterSafetyDomain.model_validate(archive["domain"])
    reference = ClusterContinuation.model_validate(archive["continuation"])
    if (
        archived_domain.context_id != report["scope_context_id"]
        or reference.start_minute != 0
        or reference.valid_until_minute != stop - start + 1
    ):
        raise ValueError("the archive does not cover the full declared forecast window")
    sampling = SecondInputPolicy(step_seconds=1)
    frozen, inputs, prepared = prepare_yanan_objective_case(args.catalog, sampling)
    source = bind_cluster_domain(prepared.domain)
    if frozen.revision != report["original_case_sha256"] or (
        scoped_domain(source, start, stop, reference.initial).context_id
        != archived_domain.context_id
    ):
        raise ValueError("frozen engineering input differs from the archived domain")
    if args.window is not None:
        window_start, window_stop = args.window
        if not start <= window_start < window_start + 1 < window_stop <= stop:
            parser.error(
                "choose a window with at least two executable minutes inside the archive"
            )
        archived_domain, reference = narrow_reference(
            source, reference, start, window_start, window_stop
        )
        start, stop = window_start, window_stop

    startup = bind_execution_start(archived_domain, reference)
    original = ClusterSafetyController(
        archived_domain, build_finite_backup=lambda _: startup
    )
    opening = tuple(
        cycle.model_copy(update={"start_second": 0})
        for cycle in prepared.external(start)
    )
    axis, device, original_peak, injected = inject_pv_shortfall(
        archived_domain, original.states, opening, args.region
    )
    fault = original.advance(prepared.observe(start), None, external=injected)
    if (
        fault.external_continuation != "unproven"
        or not original.failure
        or any(
            len(t.interval_certified) != 60 or not all(t.interval_certified)
            for t in fault.simulation
        )
    ):
        raise ValueError("expected a certified fault minute with a latched successor")
    fault_bytes = compress(
        fault.model_dump_json().encode("utf-8"), compresslevel=1, mtime=0
    )
    with fault_path.open("xb") as stream:
        stream.write(fault_bytes)

    # The original controller remains latched. Bind a new offline study to the observed
    # endpoint and preserve every future forecast and energy target on its shifted clock.
    initial = tuple(point_box(state) for state in fault.after)
    recovery = scoped_domain(archived_domain, 1, len(reference.steps) - 1, initial)
    candidate, forecast_rejoin, changed = forecast_return(
        recovery, reference, initial, axis, device
    )
    verified = verify_cluster_continuation(recovery, candidate)
    plan_bytes = json.dumps(
        {
            "domain": recovery.model_dump(mode="json"),
            "continuation": candidate.model_dump(mode="json"),
        },
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    with proof_path.open("xb") as stream:
        stream.write(plan_bytes)
    print(
        f"Certified {verified} recovery commands with rejoin at local minute {forecast_rejoin}",
        flush=True,
    )

    regional = recovery.regions[axis]
    identity = prepared.identities[axis]
    study = next(
        profile.study for name, profile in inputs.profiles if name == regional.region
    )
    feeders = mapped_receiving_feeders(
        regional.network,
        tuple(resource.bus for resource in regional.devices.resources),
        identity.branch_ids,
        study.daily_power_factor_lines,
    )
    controller = ClusterSafetyController(
        recovery, build_finite_backup=lambda _: candidate
    )
    native = ClusterBridgeTrace(trace_path)
    intervals = dict.fromkeys((region.region for region in recovery.regions), 0)
    safety_minimum: dict[str, float] = {}
    actual_rejoin: int | None = None
    failure = ""
    rows: list[dict[str, float | int | bool]] = []
    for absolute in range(start + 1, stop):
        local_minute = absolute - start - 1
        external = tuple(
            cycle.model_copy(update={"start_second": 60 * local_minute})
            for cycle in prepared.external(absolute)
        )
        step = controller.advance(prepared.observe(absolute), None, external=external)
        native.append(step)
        del controller.steps[:-1]
        for region, trace in zip(recovery.regions, step.simulation, strict=True):
            intervals[region.region] += sum(trace.interval_certified)
        if controller.failure:
            failure = controller.failure
            break
        contained = all(
            tube_contains(box, state)
            for box, state in zip(
                cluster_continuation_box_at(reference, absolute - start + 1),
                step.after,
                strict=True,
            )
        )
        if contained and actual_rejoin is None:
            actual_rejoin = absolute + 1
        rows.append(
            {
                "minute": absolute,
                "pv_power_before_mw": step.before[axis].p_mw[device],
                "pv_command_mw": step.commands[axis].p_mw[device],
                "pv_power_after_mw": step.after[axis].p_mw[device],
                "all_regions_within_reference_box": contained,
            }
        )
        for name, lower in receiving_lower_mw(step.simulation[axis], feeders).items():
            safety_minimum[name] = min(safety_minimum.get(name, lower), lower)
        if len(rows) % 5 == 0:
            print(
                f"Replayed {len(rows)}/{stop - start - 1} recovery minutes", flush=True
            )
    result = {
        "scope": "independent_offline_recovery_after_simulated_cluster_pv_shortfall",
        "archived_reference_window": archived_window,
        "original_window": [start, stop],
        "recovery_clock_origin_minute": start + 1,
        "original_case_sha256": frozen.revision,
        "archive_report_sha256": sha256(report_raw).hexdigest(),
        "reference_plan_sha256": plan_hash,
        "original_context_id": archived_domain.context_id,
        "recovery_context_id": recovery.context_id,
        "source_sha256": source_digest(),
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "fault_probe_sha256": sha256(
            Path(__file__).with_name("probe_cluster_native_faults.py").read_bytes()
        ).hexdigest(),
        "runtime_versions": research_runtime(),
        "sampling_step_seconds": 1,
        "elapsed_seconds": perf_counter() - started,
        "fault_resource": regional.devices.resources[device].resource_id,
        "original_peak_availability_mw": original_peak,
        "fault_actual_endpoint_mw": fault.after[axis].p_mw[device],
        "fault_continuation_reason": original.failure,
        "fault_archive_file": fault_path.name,
        "fault_archive_sha256": sha256(fault_bytes).hexdigest(),
        "forecast_plan_file": proof_path.name,
        "forecast_plan_sha256": sha256(plan_bytes).hexdigest(),
        "forecast_verified_minutes": verified,
        "forecast_rejoin_minute": None
        if forecast_rejoin is None
        else start + forecast_rejoin,
        "changed_reference_command_minutes": [start + minute for minute in changed],
        "actual_rejoin_minute": actual_rejoin,
        "certified_intervals_by_region": intervals,
        "feeder_receiving_lower_mw": safety_minimum,
        "failure": failure or None,
        "native_step_archive": native.manifest(),
        "minute_evidence": rows,
    }
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
