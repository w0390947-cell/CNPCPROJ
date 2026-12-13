"""Compare finite affine AC proof depths on a captured six-region execution window."""

import argparse
import json
from hashlib import sha256
from importlib.metadata import version
from math import fsum
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective
from oilfield_energy.modules.dispatch.highs import select_loss_voltage_options
from oilfield_energy.modules.power_flow.contracts import ACPathCertificate
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    bind_cluster_domain,
    certify_cluster_finite_step,
    cluster_finite_continuation,
    replay_cluster_safety,
    run_device_feedback,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterSafetyEvidence,
    ExecutionCheck,
    RegionalExecution,
)
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case


class CaptureComplete(Exception):
    """Stop reading actual samples while retaining the original forecast tail."""


def replay_window(captured, proposal, proposal_index, depth, budget, *, loss_recovery_minutes=2):
    original = captured.initial_continuation
    if original is None or not captured.steps or original.start_minute != 0:
        raise ValueError("capture requires a complete initial finite continuation and sampled steps")
    policy = captured.domain.policy.model_copy(update={
        "finite_affine_ac_bisections": depth, "loss_recovery_minutes": loss_recovery_minutes,
    })
    domain = bind_cluster_domain(captured.domain.model_copy(update={"policy": policy}))
    current = original.initial
    proofs = []
    for minute, commands in enumerate(original.commands):
        proof = certify_cluster_finite_step(domain, current, commands, minute)
        proofs.append(proof)
        current = proof.endpoints
    backup = cluster_finite_continuation(domain, 0, original.initial, original.commands, tuple(proofs))
    if domain.context_id == captured.domain.context_id and backup != original:
        raise ValueError("legacy zero-depth continuation changed when independently recomputed")

    def propose(minute, _):
        if proposal is None:
            raise ValueError("the paired case has no certified planning proposal")
        if minute != proposal_index:
            raise ValueError("paired comparison submits the archived proposal only at its original minute")
        return tuple(RegionalExecution(
            region=region.region, status="passed", time_minutes=(minute,), p_mw=(0,), q_mvar=(0,),
            p_target_mw=(0,), q_target_mvar=(0,), storage_power_mw=(0,),
            checks=(ExecutionCheck(code="AC_NETWORK", label="archived nominal candidate", status="passed"),),
            resource_p_mw=dict(zip((dev.resource_id for dev in region.devices.resources),
                                   ((p,) for p in command.p_mw), strict=True)),
            resource_q_mvar=dict(zip((dev.resource_id for dev in region.devices.resources),
                                     ((q,) for q in command.q_mvar), strict=True)),
            nominal_commands=(command,),
        ) for region, command in zip(domain.regions, proposal, strict=True))

    def stop_at_capture(step):
        if step.minute + 1 == len(captured.steps):
            raise CaptureComplete

    controller = ClusterSafetyController(domain, build_finite_backup=lambda _: backup)
    try:
        run_device_feedback(
            controller.domain, update_minutes=1, propose=propose,
            observe=lambda index: captured.steps[index].observed,
            external=lambda index: tuple(trace.external for trace in captured.steps[index].simulation),
            on_step=stop_at_capture, controller=controller,
            scale_rejected_economic=ClusterIntervalObjective("loss", budget),
            select_loss_options=select_loss_voltage_options,
        )
    except CaptureComplete:
        pass
    else:
        raise ValueError("rolling feedback ended before the capture closed")
    if controller.failure:
        raise ValueError(controller.failure)
    for recorded, actual in zip(captured.steps[:proposal_index], controller.steps[:proposal_index], strict=True):
        if actual.after != recorded.after or actual.commands != recorded.commands:
            raise ValueError("pre-proposal state or commands changed")
    return controller.evidence()


def summarized_steps(evidence, studies, start, proposal_index):
    rows = []
    regions = evidence.domain.regions
    for step in evidence.steps[proposal_index:]:
        if step.external_continuation != "certified" or len(step.simulation) != len(regions):
            raise ValueError(f"unproven external continuation at minute {step.minute}")
        counts, receiving, segments = {}, {}, {}
        for region, trace, proof in zip(regions, step.simulation, step.path.networks, strict=True):
            if not trace.interval_certified or not all(trace.interval_certified):
                raise ValueError(f"uncertified native interval in {region.region} at minute {step.minute}")
            bounds = trace.feeder_receiving_lower_mw or {}
            if not set(bounds) >= set(region.required_receiving_branches) or any(value < 0 for value in bounds.values()):
                raise ValueError(f"unproven receiving scope in {region.region} at minute {step.minute}")
            counts[region.region], receiving[region.region] = sum(trace.interval_certified), bounds
            if isinstance(proof, ACPathCertificate):
                segments[region.region] = len(proof.segments)
        rows.append({
            "minute": start + step.minute, "source": step.source, "reason": step.reason,
            "forecast_segment_counts": segments,
            "continuous_intervals_by_region": counts, "feeder_receiving_lower_mw": receiving,
            "metrics": meter_cluster_minute(absolute_metering_step(step, start), regions, studies).model_dump(mode="json"),
        })
    return rows


def absolute_metering_step(step, clock_offset):
    """Restore the original metering clock while retaining every captured sample."""
    start_second = (step.minute + clock_offset) * 60
    traces = tuple(trace.model_copy(update={
        "start_seconds": start_second,
        "external": trace.external.model_copy(update={"start_second": start_second})
        if trace.external is not None else None,
    }) for trace in step.simulation)
    return step.model_copy(update={"minute": step.minute + clock_offset, "simulation": traces})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("proposal", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--proposal-minute", type=int, required=True)
    parser.add_argument("--budget", type=float, required=True)
    parser.add_argument("--depth", type=int, choices=range(1, 6), required=True)
    parser.add_argument("--loss-recovery-minutes", type=int, choices=range(1, 11), default=2)
    args = parser.parse_args()
    code_sha256 = source_digest()
    capture_bytes, proposal_bytes = args.capture.read_bytes(), args.proposal.read_bytes()
    capture_sha256 = sha256(capture_bytes).hexdigest()
    capture, trial = json.loads(capture_bytes), json.loads(proposal_bytes)
    if trial["input_archive_sha256"] != capture_sha256:
        raise ValueError("the archived proposal does not belong to the captured inputs")
    original = ClusterSafetyEvidence.model_validate(capture["evidence"])
    if json.loads(original.model_dump_json()) != capture["evidence"]:
        raise ValueError("the legacy capture changed during JSON round-trip")
    start, stop = capture["window"]
    index = args.proposal_minute - start
    if not 0 <= index < stop - start == len(original.steps):
        raise ValueError("the original proposal must be inside the captured window")
    commands = tuple(TubeCommand.model_validate(command) for command in trial["proposal"])
    frozen, inputs, _ = prepare_yanan_objective_case(args.catalog, SecondInputPolicy())
    studies = {name: profile.study for name, profile in inputs.profiles}

    results = []
    for depth in (0, args.depth):
        start_time = perf_counter()
        evidence = replay_window(
            original, commands, index, depth, args.budget, loss_recovery_minutes=args.loss_recovery_minutes,
        )
        elapsed = perf_counter() - start_time
        archive_path = args.output.with_suffix(f".depth-{depth}.safety.json")
        with archive_path.open("xb") as stream:
            stream.write(evidence.model_dump_json().encode("utf-8"))
        archive_bytes = archive_path.read_bytes()
        saved = ClusterSafetyEvidence.model_validate_json(archive_bytes)
        replay_start = perf_counter()
        replayed = replay_cluster_safety(saved)
        replay_elapsed = perf_counter() - replay_start
        rows = summarized_steps(saved, studies, start, index)
        loss = fsum(row["metrics"]["active_loss_mwh"] for row in rows)
        voltage = fsum(row["metrics"]["mean_voltage_deviation_pu2"] * row["metrics"]["bus_hours"] for row in rows)
        results.append({
            "maximum_bisections": depth, "context_id": saved.domain.context_id,
            "archive": archive_path.name, "archive_sha256": sha256(archive_bytes).hexdigest(),
            "certified_forecast_minutes": len(saved.domain.regions[0].forecasts),
            "replayed_minutes": replayed, "feedback_seconds": elapsed, "replay_seconds": replay_elapsed,
            "active_loss_mwh": loss,
            "mean_voltage_deviation_pu2": voltage / fsum(row["metrics"]["bus_hours"] for row in rows),
            "rows": rows,
        })
        print(f"depth={depth} sources={[row['source'] for row in rows]} loss={loss:.12f} MWh", flush=True)

    report = {
        "scope": "yanan_matched_finite_affine_ac_bisection",
        "captured_window_minutes": [start, stop], "proposal_minute": args.proposal_minute,
        "budget_pu2": args.budget, "loss_recovery_minutes": args.loss_recovery_minutes,
        "capture_sha256": capture_sha256,
        "proposal_sha256": sha256(proposal_bytes).hexdigest(), "source_sha256": code_sha256,
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "case_code_sha256": frozen.code_sha256, "runtime": frozen.runtime_versions,
        "highs_version": version("highspy"), "results": results,
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
