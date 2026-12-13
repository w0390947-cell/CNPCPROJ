"""Compare full regional execution on identical archived inputs with two proof widths."""

import argparse
import json
from hashlib import file_digest, sha256
from pathlib import Path
from time import process_time

import ijson

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.studies.api import simulate_execution_path
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterSafetyDomain,
    ClusterSafetyStep,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--minutes", type=int, nargs="+", default=[0, 14, 15])
    args = parser.parse_args()
    report = json.loads(args.report.read_bytes())
    results = []
    with args.report.with_suffix(".safety.json").open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != report["safety_sha256"]:
            raise ValueError("archive does not match the service report")
        stream.seek(0)
        domain = ClusterSafetyDomain.model_validate(next(ijson.items(stream, "domain", use_float=True)))
        stream.seek(0)
        for minute, raw in enumerate(ijson.items(stream, "steps.item", use_float=True)):
            if minute not in args.minutes:
                continue
            step = ClusterSafetyStep.model_validate(raw)
            if step.minute != minute or step.external_continuation != "certified":
                raise ValueError("missing certified minute")
            for i, region in enumerate(domain.regions):
                ref = step.simulation[i]
                obs = step.observed[i]
                for grouped in (False, True):
                    start = process_time()
                    trace = simulate_execution_path(
                        cluster_model_at(region, minute), step.before[i], step.commands[i], region.network,
                        obs.load_p_mw, obs.load_q_mvar, start_seconds=minute * 60, context_id=domain.context_id,
                        external=ref.external, receiving_branches=region.required_receiving_branches,
                        group_native_ac=grouped,
                    )
                    elapsed = process_time() - start
                    if (
                        (not grouped and trace != ref) or trace.device != ref.device or trace.failure
                        or len(trace.interval_network) != 60 or not all(trace.interval_certified)
                        or trace.network[0] != ref.network[0] or trace.network[-1] != ref.network[-1]
                        or trace.closing_network != ref.closing_network
                        or any((trace.feeder_receiving_lower_mw or {})[k] < 0 for k in region.required_receiving_branches)
                    ):
                        raise ValueError(f"inconsistent simulation in {region.region} at {minute}")
                    results.append(dict(
                        minute=minute, region=region.region, grouped=grouped, cpu_seconds=elapsed,
                        unchanged=trace == ref, minimum_receiving=trace.feeder_receiving_lower_mw,
                        trace_sha256=sha256(trace.model_dump_json().encode()).hexdigest(),
                    ))
            print(minute, flush=True)
            if minute == max(args.minutes):
                break
    if len(results) != 2 * len(domain.regions) * len(args.minutes):
        raise ValueError("incomplete comparison")
    with args.output.open("x", encoding="utf8") as target:
        json.dump(dict(
            source_sha256=source_digest(), script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
            safety_sha256=report["safety_sha256"], rows=results,
        ), target, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
