"""Same-process paired CPU times on original and nearby local SVG schedules."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import process_time

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.resources.api import (
    sample_device_path,
    sample_device_power,
)
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence


def run(model, state, command, compact):
    if compact:
        return sample_device_power(model, state, command, step_seconds=15)
    trace = sample_device_path(model, state, command, step_seconds=15)
    return trace.samples[-1].state, tuple(
        (r.state.p_mw, r.state.q_mvar) for r in trace.samples[:-1]
    )


def proposals(capture):
    result = []
    for k in range(2, 6):
        step = capture.steps[k]
        for region, state, c in zip(
            capture.domain.regions, step.before, step.commands, strict=True
        ):
            model = cluster_model_at(region, k)
            result.append((model, state, c))
            for j, device in enumerate(model.resources):
                if device.kind != "svg":
                    continue
                for shift in (-0.05, 0.05, -0.1, 0.1):
                    q = list(c.q_mvar)
                    q[j] += shift
                    cmd = c.model_copy(update={"q_mvar": tuple(q)})
                    result.append((model, state, cmd))
    return result


def measure(batch, compact):
    result = []
    started = process_time()
    for inputs in batch:
        try:
            result.append(run(*inputs, compact))
        except ValueError as error:
            result.append(str(error))
    return process_time() - started, result


def benchmark(captures):
    inputs = []
    ids = []
    for p in captures:
        raw = p.read_bytes()
        ids.append(sha256(raw).hexdigest())
        inputs.extend(proposals(ClusterSafetyEvidence.model_validate_json(raw)))
    _, ref = measure(inputs, False)
    times = []
    for compact in (True, False, False, True, False, True):
        seconds, observed = measure(inputs, compact)
        if observed != ref:
            raise ValueError("different trajectory or rejection")
        times.append(dict(power_only=compact, cpu_seconds=seconds))
        print(times[-1], flush=True)
    return dict(
        source=source_digest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        input_digests=ids,
        count=len(inputs),
        rejected=sum(isinstance(x, str) for x in ref),
        times=times,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("captures", nargs="+", type=Path)
    args = parser.parse_args()
    result = benchmark(args.captures)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, allow_nan=False, indent=2)
