"""Hash native inputs separately from timed generation for paired source comparisons."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case


def run(output):
    frozen, _, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    stamps = tuple(k + j for k in (0, 355, 690, 748, 1078, 1435) for j in range(5))
    runs = []
    digests = {}
    for trial in range(3):
        elapsed = []
        for minute in stamps if trial != 1 else reversed(stamps):
            start = perf_counter()
            cycles = prepared.external(minute)
            elapsed.append(perf_counter() - start)
            if any(len(c.samples) != 61 for c in cycles) or len(cycles) != len(
                prepared.domain.regions
            ):
                raise ValueError("missing sample or region")
            digest = sha256()
            for cycle in cycles:
                digest.update(cycle.model_dump_json().encode())
            if digests.setdefault(minute, digest.hexdigest()) != digest.hexdigest():
                raise ValueError("external samples depend on evaluation order")
        runs.append(sum(elapsed))
        print(trial, runs[-1], flush=True)
        prepared.external(200)
    report = dict(
        source_sha256=source_digest(),
        revision=frozen.revision,
        digests=digests,
        total_seconds=runs,
        median_seconds=median(runs),
        script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    with output.open("x", encoding="utf8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
