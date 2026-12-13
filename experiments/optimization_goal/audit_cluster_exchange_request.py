"""Pair requested and backup native trajectories, without reusing solver estimates."""

import argparse
import gzip
import json
from hashlib import sha256
from math import fsum
from pathlib import Path
from tempfile import TemporaryDirectory

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    metered_receiving_branches,
)
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import combine_objectives
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.measure_yanan_cluster_objectives import (
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)

from .audit_cluster_native_pcc import audit_native_pcc
from .replay_cluster_ac_bisection import absolute_metering_step


def read_evidence(path, digest):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("evidence digest mismatch")
    result = ClusterSafetyEvidence.model_validate_json(raw)
    if result.failure or not result.steps:
        raise ValueError("missing uninterrupted steps")
    return result


def meter(evidence, prepared, studies, start):
    domain = evidence.domain
    meters, minima = {}, {}
    for region, identity in zip(domain.regions, prepared.identities, strict=True):
        study = studies[region.region]
        lines = yanan_line_meter_points(region.region, study.daily_power_factor_lines)
        required = metered_receiving_branches(
            region.network, identity.branch_ids, lines
        )
        if not required or required != region.required_receiving_branches:
            raise ValueError("receiving branches differ from expected mapping")
        meters[region.region] = DailyLineMeter(
            lines,
            region.network,
            identity.branch_ids,
            study.start,
            len(prepared.domain.regions[0].forecasts),
        )
        minima[region.region] = {}
    values, exchange = [], []

    def record(step):
        absolute = absolute_metering_step(step, start)
        if absolute.observed != prepared.observe(absolute.minute) or tuple(
            t.external for t in absolute.simulation
        ) != prepared.external(absolute.minute):
            raise ValueError("external inputs differ")
        for region, trace in zip(domain.regions, step.simulation, strict=True):
            for line in region.required_receiving_branches:
                bound = trace.feeder_receiving_lower_mw[line]
                if not bound >= 0:
                    raise ValueError("direction unproven")
                lowest = minima[region.region]
                lowest[line] = min(bound, lowest.get(line, bound))
        values.append(
            meter_cluster_minute(absolute, domain.regions, studies, line_meters=meters)
        )
        for k in range(1, 61):
            rows = [t.network[k] for t in step.simulation]
            if any(r.elapsed_seconds != k or r.status != "certified" for r in rows):
                raise ValueError("point clock or coverage mismatch")
            exchange.append(
                [
                    [fsum((b.low, b.high)) / 2 for b in (r.pcc_p_mw, r.pcc_q_mvar)]
                    for r in rows
                ]
            )

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "selected.jsonl.gz"
        with gzip.open(path, "wb", compresslevel=1) as stream:
            for step in evidence.steps:
                stream.write(step.model_dump_json().encode() + b"\n")
        metrics = audit_native_pcc(path, domain, len(evidence.steps), on_step=record)
    return dict(
        **metrics,
        objective=combine_objectives(values).model_dump(mode="json"),
        receiving_minima_mw=minima,
        lines={k: m.result().model_dump(mode="json") for k, m in meters.items()},
    ), exchange


def audit(path, capture, prepared, studies, revision):
    raw = path.read_bytes()
    info = json.loads(raw)
    if info["source_sha256"] != source_digest() or info["revision"] != revision:
        raise ValueError("different software or fixture")
    trial = read_evidence(path.with_suffix(".safety.json"), info["safety_sha256"])
    backup = read_evidence(capture, info["capture_sha256"])
    offset = info["opening_offset"]
    if (
        trial.domain != backup.domain
        or trial.initial_continuation != backup.initial_continuation
        # The two studies use different free-text reasons for backup operation.
        or any(a.model_copy(update={"reason": b.reason}) != b
               for a,b in zip(trial.steps[:offset],backup.steps[:offset],strict=True))
        or trial.steps[offset].before != backup.steps[offset].before
        or len(trial.steps) != len(backup.steps)
        or len(trial.steps) != info["minutes"]
    ):
        raise ValueError("not paired at opening")
    actual, observed = meter(trial, prepared, studies, info["start"])
    reference, retained = meter(backup, prepared, studies, info["start"])
    first = offset * 60
    for i, row in enumerate(info["response"], first):
        for key, samples in (("actual", observed), ("reference", retained)):
            if row[key] != [fsum(axis) for axis in zip(*samples[i], strict=True)]:
                raise ValueError("point exchange mismatch")
    if len(info["response"]) != len(observed) - first:
        raise ValueError("incomplete response")
    delta = []
    for i in (first, first + 29, first + 59, first + 119, len(observed) - 1):
        regional = {
            r.region: [v - b for v, b in zip(x, y, strict=True)]
            for r, x, y in zip(
                trial.domain.regions, observed[i], retained[i], strict=True
            )
        }
        total = [fsum(axis) for axis in zip(*regional.values(), strict=True)]
        delta.append(dict(second=i - first + 1, regional=regional, total=total))
    return dict(
        report_sha256=sha256(raw).hexdigest(),
        audit_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
        actual=actual,
        reference=reference,
        measured_delta=delta,
        exact_state_match=[
            a.after == b.after for a, b in zip(trial.steps, backup.steps, strict=True)
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    frozen, profiles, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    studies = {k: p.study for k, p in profiles.profiles}
    for report in args.reports:
        key = json.loads(report.read_bytes())["capture_sha256"]
        capture = next(
            p
            for p in report.parent.glob("*.horizon-4.safety.json")
            if sha256(p.read_bytes()).hexdigest() == key
        )
        result = audit(report, capture, prepared, studies, frozen.revision)
        with report.with_suffix(".audit.json").open("x", encoding="utf8") as stream:
            json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
        print(
            report.name,
            result["measured_delta"][2]["total"],
            result["exact_state_match"],
            flush=True,
        )
