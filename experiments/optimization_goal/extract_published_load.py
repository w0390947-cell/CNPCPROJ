"""Check published forecast midpoints against the entire paired observation archive."""

import argparse
from pathlib import Path
import json
import math
from hashlib import sha256
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from experiments.optimization_goal.cluster_load_tracking import aggregate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("observations", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.observations.read_bytes()
    d = json.loads(raw)
    f, _, p = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    if (
        d["case"] != f.revision
        or d["source"] != source_digest()
        or d["regions"] != [r.region for r in p.domain.regions]
    ):
        raise ValueError("unmatched input")
    forecast = []
    for k, y in enumerate(d["loads"]):
        if aggregate(p.observe(k)).tolist() != y:
            raise ValueError("load changed")
        row = []
        for r in p.domain.regions:
            u = r.forecasts[k]
            row.append(
                [
                    math.fsum((x.low + x.high) / 2 for x in axis)
                    for axis in (u.load_p_mw, u.load_q_mvar)
                ]
            )
        forecast.append(row)
    with args.output.open("x") as out:
        json.dump(
            dict(
                script=sha256(Path(__file__).read_bytes()).hexdigest(),
                source=d["source"],
                case=f.revision,
                observation_sha256=sha256(raw).hexdigest(),
                forecast=forecast,
            ),
            out,
            allow_nan=False,
        )


if __name__ == "__main__":
    main()
