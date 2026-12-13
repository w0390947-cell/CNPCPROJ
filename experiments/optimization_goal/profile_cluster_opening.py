"""Time a saved joint opening offer without the dispatch solver or later observations."""

import argparse
import cProfile
import gzip
import io
import json
import pstats
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective
from oilfield_energy.modules.dispatch.highs import select_loss_voltage_options
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    replay_cluster_safety,
    retained_voltage_budget,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterSafetyEvidence,
    ClusterSafetyStep,
)


def run(path, sample_count, profile):
    data = path.read_bytes()
    info = json.loads(data)
    archive = path.with_name(info["native_archive"]["file"]).read_bytes()
    header = path.with_suffix(".continuation.json").read_bytes()
    if (
        sha256(archive).hexdigest() != info["native_archive"]["sha256"]
        or sha256(header).hexdigest() != info["continuation_sha256"]
    ):
        raise ValueError("inconsistent trial")
    evidence = ClusterSafetyEvidence.model_validate_json(header)
    with gzip.GzipFile(fileobj=io.BytesIO(archive)) as f:
        requests = [
            ClusterSafetyStep.model_validate_json(f.readline())
            for _ in range(sample_count)
        ]
    initial = evidence.initial_continuation
    if initial is None or requests[0].source != "economic":
        raise ValueError("need an adopted offer and a finite backup")
    controller = ClusterSafetyController(
        evidence.domain, build_finite_backup=lambda _: initial
    )
    objective = ClusterIntervalObjective(
        "loss",
        retained_voltage_budget(
            controller.domain,
            controller.states,
            requests[0].observed,
            0,
            controller.plan,
        ),
    )
    outcome = []
    profiler = cProfile.Profile()
    for t, request in enumerate(requests):
        if request.minute != t or not request.observed:
            raise ValueError("no observations")
        # Later logged commands are fixed counterfactual inputs, never adjusted with future data.
        dispatch = request.commands if request.source == "economic" else None
        if profile:
            profiler.enable()
        clock = perf_counter()
        actual = controller.advance(
            request.observed,
            dispatch,
            external=tuple(x.external for x in request.simulation),
            scale_rejected_economic=objective,
            select_loss_options=select_loss_voltage_options,
        )
        elapsed = perf_counter() - clock
        if profile:
            profiler.disable()
        digest = sha256(actual.model_dump_json().encode()).hexdigest()
        print(t, elapsed, actual.source, digest, flush=True)
        outcome.append(
            dict(minute=t, seconds=elapsed, source=actual.source, sha256=digest)
        )
    if profile:
        pstats.Stats(profiler).strip_dirs().sort_stats("cumulative").print_stats(40)
        pstats.Stats(profiler).strip_dirs().sort_stats("time").print_stats(20)
    if replay_cluster_safety(controller.evidence()) != sample_count:
        raise ValueError("independent replay mismatch")
    return dict(
        source=source_digest(),
        reference=sha256(data).hexdigest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        profiled=profile,
        outcome=outcome,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    result = run(args.report, args.count, args.profile)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
