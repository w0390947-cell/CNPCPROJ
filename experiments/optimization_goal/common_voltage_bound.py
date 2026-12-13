"""Necessary voltage bounds at fixed P and non-SVG Q under a hypothetical common supply."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from oilfield_energy.kernel.enclosures import lower, sqrt_bounds, upper

from .audit_cluster_exchange_request import read_evidence
from .common_supply_exchange import merge


def pf_slope(pf):
    return sqrt_bounds(1 / F(pf) ** 2 - 1)[1]


def regional_limits(region, trace, second):
    """Conservative upper sending powers and absolute reactive bound at original supply."""
    g = region.network
    base = F(g.base_mva)
    low, high = F(g.voltage_min_pu) ** 2, F(g.voltage_max_pu) ** 2
    loads = trace.external.samples[second]
    state = trace.device.samples[second].state
    p = list(map(F, loads.load_p_mw))
    q = list(map(F, loads.load_q_mvar))
    qlo = q.copy()
    if p[g.slack] or q[g.slack] or g.shunt_q_mvar[g.slack]:
        raise ValueError("passive upstream terminals required")
    for i, d in enumerate(region.devices.resources):
        j = g.buses.index(d.bus)
        if j == g.slack:
            raise ValueError("resource attached to shared bus")
        p[j] -= F(state.p_mw[i])
        q[j] -= F(d.q.low if d.kind == "svg" else state.q_mvar[i])
        qlo[j] -= F(d.q.high if d.kind == "svg" else state.q_mvar[i])
    plo = p.copy()
    for i, b in enumerate(g.shunt_q_mvar):
        q[i] -= min(F(b) * low, F(b) * high)
        qlo[i] -= max(F(b) * low, F(b) * high)
    sending = {}
    for b in reversed(g.branches):
        j = b.child
        # |I|^2 = |S_receiving|^2 / |V_child|^2 in per unit. Multiply by
        # system MVA here so R and X yield physical MW and Mvar losses.
        square = max(abs(plo[j]), abs(p[j])) ** 2 + max(abs(qlo[j]), abs(q[j])) ** 2
        factor = min(F(b.rating_mva) ** 2, square) / (low * base)
        active = min(F(b.rating_mva), F(upper(p[j] + F(b.r_pu) * factor)))
        reactive = min(F(b.rating_mva), F(upper(q[j] + F(b.x_pu) * factor)))
        sending[j] = (active, reactive)
        p[b.parent] += active
        q[b.parent] += reactive
        plo[b.parent] += plo[j]
        qlo[b.parent] += qlo[j]
    active = min(p[g.slack], F(g.pcc_max_mw))
    if active < 0:
        raise ValueError("no nonnegative import possible")
    reactive = max(abs(q[g.slack]), abs(qlo[g.slack]))
    if g.enforce_power_factor:
        reactive = min(reactive, active * pf_slope(g.pf_min))
        roots = [b.child for b in g.branches if b.parent == g.slack]
        if len(roots) == 1:
            j = roots[0]
            sending[j] = (active, min(sending[j][1], reactive))
    return active, reactive, sending


def necessary(domain, grid, step, second):
    nominal = F(grid.base_mva)
    root = grid.branches[0]
    limits = [
        regional_limits(r, t, second)
        for r, t in zip(domain.regions, step.simulation, strict=True)
    ]
    p = sum((a for a, _, _ in limits), F())
    q = sum((b for _, b, _ in limits), F())
    loss = min(F(root.rating_mva) ** 2, p**2 + q**2) / (
        nominal * F(grid.voltage_min_pu) ** 2
    )
    p = min(F(grid.pcc_max_mw), p + loss * F(root.r_pu))
    q = min(q + loss * F(root.x_pu), p * pf_slope(grid.pf_min))
    # For a branch with ideal sending tap a, v_j = v_i/a² - 2(rP+xQ)/Sbase
    # + (r²+x²)|I|². Dropping the nonnegative last term gives a lower bound.
    shared = (
        F(grid.slack_voltage_pu) ** 2
        - 2 * (F(root.r_pu) * p + F(root.x_pu) * q) / nominal
    )
    forced = {}
    for region, (_, _, supply) in zip(domain.regions, limits, strict=True):
        g = region.network
        values = {g.slack: shared}
        for b in g.branches:
            ps, qs = supply[b.child]
            v = (
                values[b.parent] / F(b.tap) ** 2
                - 2 * (F(b.r_pu) * ps + F(b.x_pu) * qs) / nominal
            )
            values[b.child] = v
            if v > F(g.voltage_max_pu) ** 2:
                forced[f"{region.region}/{g.buses[b.child]}"] = lower(sqrt_bounds(v)[0])
    return dict(lower_shared_squared=lower(shared), forced=forced)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--stride", type=int, choices=(1, 5, 10, 30), default=30)
    args = parser.parse_args()
    evidence = {}
    for path in args.reports:
        row = json.loads(path.read_bytes())
        capture = next(
            p
            for p in path.parent.glob("*.horizon-4.safety.json")
            if sha256(p.read_bytes()).hexdigest() == row["capture_sha256"]
        )
        ref = read_evidence(capture, row["capture_sha256"])
        grid, _ = merge(ref.domain, 0.12, 1.02)
        points = [
            dict(minute=step.minute, second=t, **necessary(ref.domain, grid, step, t))
            for step in ref.steps
            for t in range(0, 61, args.stride)
        ]
        evidence[path.stem] = dict(capture=row["capture_sha256"], points=points)
        print(
            path.stem, len(points), sum(bool(r["forced"]) for r in points), flush=True
        )
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(
            dict(
                scope="necessary_condition_fixed_p_non_svg_q_at_constant_1.02_pu",
                script=sha256(Path(__file__).read_bytes()).hexdigest(),
                evidence=evidence,
            ),
            stream,
            indent=2,
            allow_nan=False,
        )
