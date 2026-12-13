"""Upper bound an announced plateau by inverting the fixed-injection voltage relaxation."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import upper, sqrt_bounds

from .audit_cluster_exchange_request import read_evidence
from .common_supply_exchange import merge
from .common_voltage_bound import necessary


def factors(domain):
    result = {}
    for r in domain.regions:
        g = r.network
        taps = {g.slack: F(1)}
        for branch in g.branches:
            taps[branch.child] = taps[branch.parent] * F(branch.tap) ** 2
            result[f"{r.region}/{g.buses[branch.child]}"] = (
                taps[branch.child],
                F(g.voltage_max_pu) ** 2,
            )
    return result


def derive(folder, offer):
    raw = offer.read_bytes()
    data = json.loads(raw)
    digest = data["capture"]
    capture = next(
        p
        for p in folder.glob("*.horizon-4.safety.json")
        if sha256(p.read_bytes()).hexdigest() == digest
    )
    ref = read_evidence(capture, digest)
    requested, peak = data["requested"], data["peak"]
    if data["source"] != source_digest() or data["profile"][3:5] != [peak, peak]:
        raise ValueError("invalid offer binding")
    grid, _ = merge(ref.domain, 0.12, requested)
    if grid.branches[0].tap != 1 or any(
        g.network.base_mva != grid.base_mva for g in ref.domain.regions
    ):
        raise ValueError("source relaxation mismatch")
    by_bus = factors(ref.domain)
    ceilings = []
    # During the full plateau, coefficient of the source squared voltage
    # at a node is the reciprocal product of squared sending taps.
    for second in range(61):
        bound = necessary(ref.domain, grid, ref.steps[3], second)
        for bus, floor in bound["forced"].items():
            factor, limit = by_bus[bus]
            square = F(requested) ** 2 - factor * (F(floor) ** 2 - limit)
            ceiling = upper(sqrt_bounds(square)[1])
            ceilings.append((ceiling, second, bus))
    row = dict(
        offer_sha256=sha256(raw).hexdigest(),
        capture=digest,
        peak=peak,
        requested=requested,
        plateau_samples=61,
    )
    if ceilings:
        limit, second, bus = min(ceilings)
        row.update(
            necessary_upper_pu=limit,
            second=second,
            bus=bus,
            gap_upper_pu=upper(F(limit) - F(peak)),
        )
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("offers", type=Path, nargs="+")
    args = parser.parse_args()
    result = dict(
        scope="offline_necessary_plateau_at_original_P_and_non_SVG_Q",
        source=source_digest(),
        scripts={
            k: sha256(Path(__file__).with_name(k + ".py").read_bytes()).hexdigest()
            for k in (
                "invert_common_voltage_bound",
                "common_supply_exchange",
                "common_voltage_bound",
            )
        },
        rows={p.stem: derive(p.parent.parent, p) for p in args.offers},
    )
    with args.output.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2, allow_nan=False)
