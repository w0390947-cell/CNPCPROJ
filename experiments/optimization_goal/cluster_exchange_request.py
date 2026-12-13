"""Test a one-minute incremental tie-line P/Q request on a frozen cluster window."""

import argparse
import json
from hashlib import sha256
from math import fsum, isfinite
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.highs import select_exchange_options
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    propose_exchange,
    replay_cluster_safety,
)
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .cluster_load_tracking import aggregate, predict
from .issued_load_schedule import expected_load
from .published_load_tracking import fit
from .replay_cluster_ac_bisection import absolute_metering_step


def measure(step, second):
    points = [trace.network[second] for trace in step.simulation]
    if any(
        point.elapsed_seconds != second or point.status != "certified"
        for point in points
    ):
        raise ValueError("unproven or misaligned native observation")
    return [
        fsum((getattr(x, field).low + getattr(x, field).high) / 2 for x in points)
        for field in ("pcc_p_mw", "pcc_q_mvar")
    ]


def run(args):
    source = source_digest()
    raw = args.capture.read_bytes()
    original = ClusterSafetyEvidence.model_validate_json(raw)
    saved = original.initial_continuation
    request = (args.delta_p, args.delta_q)
    if (
        saved is None
        or original.failure
        or any(step.source != "backup" for step in original.steps)
        or not 0 <= args.offset < len(original.steps) - 1
        or not all(map(isfinite, request))
    ):
        raise ValueError(
            "requires an uninterrupted native backup and an in-range request"
        )
    frozen, _, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    controller = ClusterSafetyController(
        original.domain, build_finite_backup=lambda _: saved
    )
    report = {}
    proposal = None
    history = []
    if args.compensate or args.published:
        # Only released openings. No sample later than the decision is used.
        history = [
            aggregate(prepared.observe(t))
            for t in range(max(0, args.start + args.offset - 62), args.start)
        ]
    for step in original.steps:
        absolute = absolute_metering_step(step, args.start)
        minute = args.start + step.minute
        if step.observed != prepared.observe(minute) or tuple(
            t.external for t in absolute.simulation
        ) != prepared.external(minute):
            raise ValueError(f"input mismatch at {minute}")
        candidate = None
        if (args.compensate or args.published) and step.minute <= args.offset:
            history.append(aggregate(step.observed))
        if step.minute == args.offset:
            if (
                controller.states != step.before
                or step.commands != saved.commands[step.minute]
            ):
                raise ValueError("opening or retained instruction differs")
            start = perf_counter()
            if args.published:
                issued = [
                    expected_load(prepared.ports, k)
                    for k in range(minute + 1 - len(history), minute + 2)
                ]
                trend = fit(history, issued).sum(axis=0).tolist()
            elif args.compensate:
                trend = predict(history).sum(axis=0).tolist()
            else:
                trend = (0.0, 0.0)
            dispatch = tuple(t - d for t, d in zip(request, trend, strict=True))
            limits = tuple(args.tolerance) if args.tolerance is not None else None
            proposal = propose_exchange(
                controller,
                step.observed,
                dispatch,
                select_exchange_options,
                maximum_shortfall=limits,
            )
            candidate = proposal.commands
            report = dict(
                requested_delta=request,
                dispatch_delta=dispatch,
                load_compensation=trend,
                measured_history_minutes=len(history),
                compensation_method="issued_ridge"
                if args.published
                else ("regional_ar2" if args.compensate else "hold"),
                issued_scripts={
                    key: sha256(
                        Path(__file__).with_name(key + ".py").read_bytes()
                    ).hexdigest()
                    for key in ("issued_load_schedule", "published_load_tracking")
                }
                if args.published
                else {},
                forecast_script_sha256=sha256(
                    Path(__file__).with_name("cluster_load_tracking.py").read_bytes()
                ).hexdigest(),
                nominal=proposal.nominal,
                tolerance=limits,
                predicted_delta=proposal.predicted,
                menus=proposal.menus,
                selected=proposal.selected,
                rejections=proposal.rejected,
                regional_exclusions=proposal.regional_exclusions,
                filtered=proposal.filtered,
                regions=[r.region for r in controller.domain.regions],
                proposal_seconds=perf_counter() - start,
            )
            print(
                "Proposal",
                proposal.selected,
                proposal.rejected,
                proposal.regional_exclusions,
                flush=True,
            )
        elif step.minute == args.offset + 1 and proposal is not None:
            start = perf_counter()
            try:
                candidate = proposal.recovery_at(controller)
            except ValueError as exc:
                report["restore_rejection"] = str(exc)
            report["restore_seconds"] = perf_counter() - start
        moved = controller.advance(
            step.observed,
            candidate,
            "no certified response",
            external=tuple(t.external for t in step.simulation),
        )
        if step.minute == args.offset:
            report.update(
                admission=moved.source,
                reason=moved.reason,
                exact_adoption=moved.commands == candidate,
            )
            if not report["exact_adoption"]:
                proposal = None
        elif step.minute == args.offset + 1:
            report.update(
                restore_source=moved.source, restored=moved.after == step.after
            )
            print("Restoration", moved.source, report["restored"], flush=True)
    evidence = controller.evidence()
    start = perf_counter()
    replayed = replay_cluster_safety(evidence)
    report["replay_seconds"] = perf_counter() - start
    if source_digest() != source or replayed != len(original.steps) or evidence.failure:
        raise ValueError("unverified execution")
    response = []
    for base, modified in zip(
        original.steps[args.offset :], evidence.steps[args.offset :], strict=True
    ):
        for t in range(1, 61):
            reference = measure(base, t)
            actual = measure(modified, t)
            response.append(
                dict(
                    second=len(response) + 1,
                    actual=actual,
                    reference=reference,
                    delta=[x - y for x, y in zip(actual, reference, strict=True)],
                )
            )
    target = [x + y for x, y in zip(report["nominal"], request, strict=True)]
    report.update(
        scope="synthetic_incremental_request_with_certified_return_attempt",
        absolute_error_at_60=[
            v - t for v, t in zip(response[59]["actual"], target, strict=True)
        ],
        incremental_error_at_60=[
            v - t for v, t in zip(response[59]["delta"], request, strict=True)
        ],
        minutes=replayed,
        start=args.start,
        opening_offset=args.offset,
        response=response,
        target=target,
        terminal_equal=evidence.steps[-1].after == original.steps[-1].after,
        capture_sha256=sha256(raw).hexdigest(),
        revision=frozen.revision,
        source_sha256=source,
        script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    encoded = evidence.model_dump_json().encode()
    with args.output.with_suffix(".safety.json").open("xb") as stream:
        stream.write(encoded)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(
            dict(**report, safety_sha256=sha256(encoded).hexdigest()),
            stream,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
    print(
        report["admission"],
        report["selected"],
        response[59]["delta"],
        report["terminal_equal"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--offset", type=int, default=2)
    parser.add_argument("--delta-p", type=float, required=True)
    parser.add_argument("--delta-q", type=float, required=True)
    forecasts = parser.add_mutually_exclusive_group()
    forecasts.add_argument(
        "--compensate",
        action="store_true",
        help="Target the same absolute endpoint with a causal load increment estimate.",
    )
    forecasts.add_argument(
        "--published",
        action="store_true",
        help="Correct the request using published opening schedules and past measurements.",
    )
    parser.add_argument("--tolerance", type=float, nargs=2, metavar=("MW", "MVAR"))
    run(parser.parse_args())
