"""Fingerprint the complete binary64 bands across disturbance knots and saturation."""

import argparse
import json
import random
from hashlib import sha256
from pathlib import Path
from struct import pack
from time import perf_counter

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.studies.api import (
    captured_load_observation_bounds,
    captured_renewable_observation_bounds,
)
from oilfield_energy.modules.studies.contracts import SecondInputPolicy


def run(output):
    rng = random.Random(821)
    signatures = sha256()
    count = points = 0
    start = perf_counter()
    for step in (1, 5, 10):
        for knot in (1, 3, 7, 10, 29, 30, 43, 60, 91):
            policy = SecondInputPolicy(step_seconds=step, correlation_seconds=knot)
            for k in range(120):
                power = rng.choice([0.0, 1.0, rng.uniform(0.001, 50), 2.0**-100])
                cap = power * rng.choice([0.5, 1.0, 1.005, 2.0])
                second = k + step
                duration = step * rng.randint(0, 60 // step)
                observed = power * (1 + policy.load_fraction * rng.uniform(-1, 1))
                renewable = min(cap, observed)
                prior = (second - step, observed) if k % 2 else None
                old = (second - step, renewable) if k % 2 else None
                for series in (
                    captured_load_observation_bounds(
                        observed,
                        power,
                        second,
                        duration,
                        policy,
                        previous_observation=prior,
                    ),
                    captured_renewable_observation_bounds(
                        renewable,
                        power,
                        cap,
                        second,
                        duration,
                        policy,
                        previous_observation=old,
                    ),
                ):
                    if len(series) != 1 + duration // step:
                        raise ValueError("unaligned series")
                    count += 1
                    points += len(series)
                    for row in series:
                        signatures.update(pack(">dd", row.low, row.high))
    elapsed = perf_counter() - start
    report = dict(
        cases=count,
        points=points,
        seconds=elapsed,
        source=source_digest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        bands=signatures.hexdigest(),
    )
    print(report)
    with output.open("x", encoding="utf8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
