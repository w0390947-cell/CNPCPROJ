"""Replay an archived cluster window with a missing dispatch at its opening."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective
from oilfield_energy.modules.dispatch.highs import select_loss_voltage_options
from oilfield_energy.modules.resources.api import sample_device_path
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import ClusterSafetyController, replay_cluster_safety
from oilfield_energy.workflows.cluster_execution.api import (
    cluster_model_at, observe_objectives, combine_objectives, summarize_objectives,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .replay_cluster_ac_bisection import absolute_metering_step, summarized_steps


def nominal_budget(domain, minute, states, observed, continuation):
    """Use only the current observation and published backup forecast and commands."""
    start = minute - continuation.start_minute
    count = domain.policy.loss_recovery_minutes
    if start < 0 or start + count > len(continuation.commands):
        raise ValueError("incomplete backup for the recovery horizon")
    metrics = []
    for i, (region, state, opening) in enumerate(zip(domain.regions, states, observed, strict=True)):
        points = []
        for offset in range(count):
            forecast = opening if not offset else region.forecasts[minute + offset]
            model = cluster_model_at(region, minute + offset)
            loads = [tuple((v.low + v.high)/2 for v in values)
                     for values in (forecast.load_p_mw, forecast.load_q_mvar)]
            command = continuation.commands[start + offset][i]
            path = sample_device_path(model, state, command, step_seconds=15)
            for sample in path.samples[:-1]:
                point = observe_objectives(region.network, model, *loads,
                                           sample.state.p_mw, sample.state.q_mvar)
                points.append((point, 15/3600, 0.0, 0.0))
            state = path.samples[-1].state
        metrics.append(summarize_objectives(points))
    return combine_objectives(metrics).mean_voltage_deviation_pu2


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--capture-start", type=int, required=True)
    parser.add_argument("--opening-offset", type=int, default=2)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--budget", type=float, default=0.01845)
    choice.add_argument("--match-backup", action="store_true")
    args = parser.parse_args()

    source_sha = source_digest()
    raw = args.capture.read_bytes()
    captured = ClusterSafetyEvidence.model_validate_json(raw)
    if not 0 <= args.opening_offset < len(captured.steps):
        parser.error("opening must be inside the captured window")
    continuation = captured.initial_continuation
    if continuation is None or any(step.source != "backup" for step in captured.steps):
        raise ValueError("capture requires an uninterrupted backup run")
    if tuple(step.minute for step in captured.steps) != tuple(range(len(captured.steps))):
        raise ValueError("capture requires a contiguous local clock starting at zero")
    _, profiles, prepared = prepare_yanan_objective_case(Path("artifacts/research-versions"), SecondInputPolicy())
    studies = {name: profile.study for name, profile in profiles.profiles}
    controller = ClusterSafetyController(captured.domain, build_finite_backup=lambda _: continuation)
    objective = ClusterIntervalObjective("loss", args.budget)
    opening_seconds = 0.0
    for recorded in captured.steps:
        minute = recorded.minute + args.capture_start
        absolute = absolute_metering_step(recorded, args.capture_start)
        if recorded.observed != prepared.observe(minute) or (
            tuple(trace.external for trace in absolute.simulation) != prepared.external(minute)
        ):
            raise ValueError(f"capture differs from the frozen samples at minute {minute}")
        samples = tuple(trace.external for trace in recorded.simulation)
        if any(series is None for series in samples):
            raise ValueError("replay requires recorded native samples")
        opening = recorded.minute == args.opening_offset
        started = perf_counter()
        if opening and args.match_backup:
            budget = nominal_budget(captured.domain, recorded.minute, recorded.before,
                                    recorded.observed, continuation)
            objective = ClusterIntervalObjective("loss", budget)
        step = controller.advance(
            recorded.observed, None, "no certified rolling dispatch",
            external=tuple(series for series in samples if series is not None),
            scale_rejected_economic=objective, select_loss_options=select_loss_voltage_options,
            allow_loss_recovery=opening,
        )
        if opening:
            opening_seconds = perf_counter() - started
            print(f"Minute {minute}: {step.source} in {opening_seconds:.2f}s", flush=True)
        if recorded.minute < args.opening_offset and (step.commands, step.after) != (recorded.commands, recorded.after):
            raise ValueError(f"opening device state changed at minute {minute}")
    evidence = controller.evidence()
    replayed = replay_cluster_safety(evidence)
    rows = summarized_steps(evidence, studies, args.capture_start, args.opening_offset)
    baseline = [
        meter_cluster_minute(absolute_metering_step(step, args.capture_start), captured.domain.regions, studies)
        for step in captured.steps[args.opening_offset:]
    ]
    if source_digest() != source_sha:
        raise ValueError("source changed during the archived local recovery test")
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({
            "scope": "native_cluster_recovery_when_dispatch_missing",
            "source_sha256": source_sha,
            "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "capture_sha256": sha256(raw).hexdigest(),
            "budget_pu2": objective.voltage_budget_pu2,
            "budget_source": "opening_backup" if args.match_backup else "absolute",
            "first_cycle_wall_seconds": opening_seconds,
            "replayed_minutes": replayed,
            "baseline_metrics": [value.model_dump() for value in baseline],
            "replayed_rows": rows,
        }, stream, indent=2, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
