"""Refine only undecided common-supply seconds by outward affine subdivision."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.resources.api import sample_device_path
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at

from .audit_cluster_exchange_request import read_evidence
from .audit_common_svg import check, enclosed
from .common_supply_exchange import merge
from .continuous_supply import exact_net


def partition(grid, axes, regions, left, right, level=0):
    a, b = left[0], right[0]
    rows = (
        (lower(min(a, b)), enclosed(left[1]), enclosed(left[2])),
        (upper(max(a, b)), enclosed(right[1]), enclosed(right[2])),
    )
    answer, reason = check(grid, axes, regions, rows)
    if answer is None:
        if level >= 5:
            return [dict(width=2.0 ** (-level), reason=reason)]
        mid = (
            (a + b) / 2,
            *(
                tuple((u + v) / 2 for u, v in zip(x, y, strict=True))
                for x, y in zip(left[1:], right[1:], strict=True)
            ),
        )
        return partition(grid, axes, regions, left, mid, level + 1) + partition(
            grid, axes, regions, mid, right, level + 1
        )
    proofs, floors = answer
    item = proofs["joint"]
    return [
        dict(
            width=2.0 ** (-level),
            minimum=min(v.low for v in item.voltage_bounds),
            maximum=max(v.high for v in item.voltage_bounds),
            receiving_lower=floors,
            loading=max(
                upper(F(s) / F(b.rating_mva))
                for s, b in zip(item.branch_mva_upper, grid.branches, strict=True)
            ),
            exchange={
                key: [v.pcc_p_mw.low, v.pcc_q_mvar.low, v.pcc_q_mvar.high]
                for key, v in proofs.items()
            },
        )
    ]


def refine(audit, folder):
    raw = audit.read_bytes()
    base = json.loads(raw)
    data = (folder / audit.name).read_bytes()
    if (
        base["input_sha256"] != sha256(data).hexdigest()
        or base["source"] != source_digest()
        or base["script"]
        != sha256(
            Path(__file__).with_name("audit_common_svg.py").read_bytes()
        ).hexdigest()
    ):
        raise ValueError("changed underlying study")
    plan = json.loads(data)
    capture = next(
        p
        for p in folder.parent.glob("*.horizon-4.safety.json")
        if sha256(p.read_bytes()).hexdigest() == plan["capture"]
    )
    ref = read_evidence(capture, plan["capture"])
    grid, axes = merge(ref.domain, 0.12, 1.0)
    regions = ref.domain.regions
    states = ref.steps[0].before
    covered = [
        t for w in base["windows"] for t in range(w["start"], w["start"] + w["width"])
    ]
    pending = set(map(int, base["unproven"]))
    if sorted(covered + list(pending)) != list(range(len(ref.steps) * 60)):
        raise ValueError("gap or overlap")
    detail = {}
    for k, (step, row) in enumerate(zip(ref.steps, plan["commands"], strict=True)):
        paths = [
            sample_device_path(cluster_model_at(r, k), s, TubeCommand.model_validate(c))
            for r, s, c in zip(regions, states, row["commands"], strict=True)
        ]
        states = tuple(p.samples[-1].state for p in paths)

        def sample(t):
            axes_pq = [[F(0)] * len(grid.buses) for _ in range(2)]
            for r, (ids, _), path, trace in zip(
                regions, axes, paths, step.simulation, strict=True
            ):
                net = exact_net(r, trace.external.samples[t], path.samples[t].state)
                for axis, values in zip(axes_pq, net, strict=True):
                    for j, x in zip(ids, values, strict=True):
                        axis[j] += x
            return (F(plan["records"][61 * k + t]["source"]), *axes_pq)

        for t in range(60):
            idx = k * 60 + t
            if idx in pending:
                results = partition(grid, axes, regions, sample(t), sample(t + 1))
                if sum(F(x["width"]) for x in results) != 1:
                    raise ValueError("incomplete second")
                detail[idx] = results
    failed = [t for t, rows in detail.items() if any("reason" in row for row in rows)]
    return dict(
        original_sha256=sha256(raw).hexdigest(),
        source=source_digest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        resolved=len(pending) - len(failed),
        unproven=failed,
        partitions=detail,
        certified_seconds=len(covered) + len(pending) - len(failed),
        exact_return=states == ref.steps[-1].after,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("audit", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = refine(args.audit, args.folder)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
    print(result["certified_seconds"], result["exact_return"], result["unproven"])
