"""Paired late-load perturbations, unchanged equipment, certified regional endpoint separation."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import certify_ac_box
from oilfield_energy.modules.power_flow.contracts import PowerInterval

from .audit_cluster_exchange_request import read_evidence
from .continuous_supply import SupplyBounds, exact_net


def separate(a, b):
    """For any common target, one endpoint has error at least half this distance."""
    return max(F(), F(b[0]) - F(a[1]), F(a[0]) - F(b[1]))


def path(region, trace, amplitude):
    rows = []
    for t, (obs, device) in enumerate(
        zip(trace.external.samples, trace.device.samples, strict=True)
    ):
        if t != device.elapsed_seconds:
            raise ValueError("unexpected clock")
        ratio = amplitude * F(max(t - 30, 0), 30)
        original = exact_net(region, obs, device.state)
        rows.append(
            tuple(
                tuple(x + ratio * F(y) for x, y in zip(axis, load, strict=True))
                for axis, load in zip(
                    original, (obs.load_p_mw, obs.load_q_mvar), strict=True
                )
            )
        )
    proof = SupplyBounds(region.network)
    proof.add(rows)
    if proof.seconds != 60 or proof.direction_unproven:
        raise ValueError("unverified receiving paths")
    p, q = (
        tuple(PowerInterval(low=lower(v), high=upper(v)) for v in axis)
        for axis in rows[-1]
    )
    box = certify_ac_box(region.network, p, q)
    if not box.certified or not box.pcc_p_mw or not box.pcc_q_mvar:
        raise ValueError("uncertified endpoint")
    return proof.report(), (box.pcc_p_mw, box.pcc_q_mvar)


def scenario(capture, minute, amplitude):
    regional = {}
    endpoints = []
    step = capture.steps[minute]
    for region, trace in zip(capture.domain.regions, step.simulation, strict=True):
        if trace.failure or not all(trace.interval_certified):
            raise ValueError("incomplete reference")
        info, power = path(region, trace, amplitude)
        regional[region.region] = info
        endpoints.append(power)
    totals = [
        (lower(sum(F(v.low) for v in axis)), upper(sum(F(v.high) for v in axis)))
        for axis in zip(*endpoints, strict=True)
    ]
    return dict(regional=regional, endpoint=totals)


def study(report, amplitude):
    raw = report.read_bytes()
    data = json.loads(raw)
    if data["source_sha256"] != source_digest():
        raise ValueError("unmatched source")
    ref = next(
        p
        for p in report.parent.glob("*.horizon-4.safety.json")
        if sha256(p.read_bytes()).hexdigest() == data["capture_sha256"]
    )
    capture = read_evidence(ref, data["capture_sha256"])
    minute = data["opening_offset"]
    if capture.steps[minute].source != "backup":
        raise ValueError("same published backup required")
    low, high = (scenario(capture, minute, s * amplitude) for s in (-1, 1))
    gap = [
        separate(a, b) for a, b in zip(low["endpoint"], high["endpoint"], strict=True)
    ]
    return dict(
        report=sha256(raw).hexdigest(),
        capture=data["capture_sha256"],
        minute=minute + data["start"],
        low=low,
        high=high,
        worst_error_lower=[lower(x / 2) for x in gap],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--fraction", default="0.001")
    args = parser.parse_args()
    amp = F(args.fraction)
    if not 0 < amp < 1:
        parser.error("require a positive sub-unit perturbation")
    results = {}
    for p in args.reports:
        result = study(p, amp)
        results[p.stem] = result
        print(p.stem, result["worst_error_lower"], flush=True)
    with args.output.open("x", encoding="utf8") as out:
        json.dump(
            dict(
                scope="synthetic_fixed_backup_only_separate_regional_AC",
                source=source_digest(),
                amplitude=str(amp),
                results=results,
                scripts={
                    k: sha256(
                        Path(__file__).with_name(k + ".py").read_bytes()
                    ).hexdigest()
                    for k in ("exchange_uncertainty_pair", "continuous_supply")
                },
            ),
            out,
            allow_nan=False,
            indent=2,
        )
