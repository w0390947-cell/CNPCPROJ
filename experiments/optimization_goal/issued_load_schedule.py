"""Aggregate synchronized open-time load schedules, before execution disturbances."""

import argparse
import json
from hashlib import sha256
from math import fsum
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case


def expected_load(ports, minute, *, held=False):
    if type(minute) is not int or minute < 0:
        raise ValueError("invalid clock")
    result = []
    for port in ports:
        profile = port.inputs
        period, elapsed = divmod(minute, profile.step_minutes)
        weight = elapsed / profile.step_minutes
        pair = []
        for axis in (profile.p_load_mw, profile.q_load_mvar):
            if period >= len(axis):
                raise ValueError("forecast exhausted")
            following = period if held else min(period + 1, len(axis) - 1)
            pair.append(
                fsum(
                    (1 - weight) * u + weight * v
                    for u, v in zip(axis[period], axis[following], strict=True)
                )
            )
        result.append(pair)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.observations.read_bytes()
    data = json.loads(raw)
    frozen, _, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    if (
        frozen.revision != data["case"]
        or source_digest() != data["source"]
        or data["regions"] != [p.region for p in prepared.ports]
        or any(len(r.forecasts) != len(data["loads"]) for r in prepared.domain.regions)
    ):
        raise ValueError("unmatched published schedules")
    forecast = [expected_load(prepared.ports, k) for k in range(len(data["loads"]))]
    for k, row in enumerate(forecast):
        for region, values in zip(prepared.domain.regions, row, strict=True):
            box = region.forecasts[k]
            for x, axis in zip(values, (box.load_p_mw, box.load_q_mvar), strict=True):
                if not fsum(v.low for v in axis) <= x <= fsum(v.high for v in axis):
                    raise ValueError("opening falls outside published envelope")
    with args.output.open("x", encoding="utf8") as out:
        json.dump(
            dict(
                script=sha256(Path(__file__).read_bytes()).hexdigest(),
                observation_sha256=sha256(raw).hexdigest(),
                source=source_digest(),
                case=frozen.revision,
                forecast=forecast,
                scope="nominal_openings_with_published_linear_interpolation",
            ),
            out,
            allow_nan=False,
        )


if __name__ == "__main__":
    main()
