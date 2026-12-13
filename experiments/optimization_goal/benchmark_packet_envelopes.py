"""Differential benchmark for internal bus injection enclosures, not a command authorization."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from math import inf, nextafter
from pathlib import Path
from random import Random
from time import process_time_ns

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.contracts import PowerInterval as I
from oilfield_energy.modules.resources.api import sample_device_path
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
    TubeResource,
)
from oilfield_energy.workflows.single_execution.api import RenewableForecastAdmission
from oilfield_energy.workflows.single_execution.contracts import PublishedMinuteBounds
from tests.support.ac_envelope import network


def case(size, seed):
    rng = Random(seed)
    grid = network()
    resources = tuple(
        TubeResource(
            resource_id=f"r{i}",
            bus="1",
            kind=("wind", "pv", "svg")[i % 3],
            p=I(low=0, high=1),
            q=I(low=-1, high=1),
            alpha_p=1,
            ramp_p_mw=1,
            s_mva=1,
            q_over_p=0.5 if i % 3 == 0 else None,
        )
        for i in range(size)
    )
    model = MultiDeviceModel(
        resources=resources,
        storages=(),
        alpha_q=1,
        aggregate_q_ramp_mvar=size,
        step_minutes=1,
        context_id="exact-envelopes",
    )
    p = tuple(0.5 if i % 3 != 2 else 0.0 for i in range(size))
    q = tuple(0.125 if i % 2 == 0 else -0.125 for i in range(size))
    state = MultiDeviceState(p_mw=p, q_mvar=q, storage_energy_mwh={})
    cmd = TubeCommand(p_mw=p, q_mvar=q)
    path = sample_device_path(model, state, cmd)
    z = I(low=0, high=0)
    values = (z, z)
    bounds = PublishedMinuteBounds(
        (values,) * 61, (values,) * 61, ((1.0,) * size,) * 61
    )
    incoming = PublishedMinuteBounds(
        (values,) * 61, (values,) * 61, ((0.0,) * size,) * 61
    )
    verifier = RenewableForecastAdmission(
        grid, model, (path, path), (bounds, bounds, incoming), clock=lambda: 0.0
    )
    axes = tuple(j for j in range(size) if j % 3 != 2 and (j + seed) % 4 != 0)
    critical = (
        0.0,
        nextafter(0, inf),
        0.25,
        nextafter(0.25, 0),
        nextafter(0.25, inf),
        0.5,
        nextafter(0.5, 0),
        nextafter(0.5, inf),
        nextafter(1, 0),
        1.0,
    )
    changed = tuple(
        tuple(
            F(rng.choice(critical) if rng.random() < 0.6 else rng.random())
            for _ in axes
        )
        for _ in range(121)
    )
    available = tuple(
        tuple(rng.choice(critical) if seed % 3 == 0 else 1.0 for _ in p)
        for _ in range(121)
    )
    return verifier, axes, changed, available


def run():
    h = sha256()
    records = []
    for n in (1, 4, 12, 32):
        for seed in range(12):
            verifier, axes, values, floors = case(n, seed)
            start = process_time_ns()
            rows = verifier._injection_envelopes(axes, values, floors, None)
            duration = process_time_ns() - start
            if len(rows) != 121:
                raise ValueError("missing second")
            digest = sha256(repr(rows).encode()).hexdigest()
            h.update(bytes.fromhex(digest))
            records.append(dict(size=n, seed=seed, hash=digest, cpu_ns=duration))
    return dict(
        source=source_digest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        scenarios=records,
        output=h.hexdigest(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    data = run()
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(data, stream, indent=2)
