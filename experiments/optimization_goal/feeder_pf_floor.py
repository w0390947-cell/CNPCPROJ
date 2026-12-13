"""Necessary import for an optional instantaneous PF target on a radial two-branch chain."""

import argparse
import gzip
import json
from fractions import Fraction as F
from functools import lru_cache
from hashlib import sha256
from math import fsum, hypot
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, sqrt_bounds
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

from .single_native_replay import SingleNativeMinute


def candidates(domain):
    grid = domain.network
    occupied = {d.bus for d in domain.devices.resources}
    for i, line in enumerate(grid.branches):
        m = line.child
        if (
            line.parent != grid.slack
            or grid.shunt_q_mvar[m] != 0
            or grid.buses[m] in occupied
        ):
            continue
        children = [j for j, b in enumerate(grid.branches) if b.parent == m]
        if len(children) == 1:
            yield i, children[0]


def coefficients(grid, i, j, target):
    """Return C,B,A such that A*P^2+B*P >= C is necessary, in per unit."""
    line, tr = grid.branches[i], grid.branches[j]
    if line.child != tr.parent or line.parent != grid.slack or not 0 < target <= 1:
        raise ValueError("invalid chain or target")
    r, x, R, X = map(F, (line.r_pu, line.x_pu, tr.r_pu, tr.x_pu))
    if min(r, x, R, X) < 0 or r + x + R + X == 0:
        raise ValueError("require nonnegative series impedances")
    a, b = F(line.tap), F(tr.tap)
    slope = F(sqrt_bounds(1 / F(target) ** 2 - 1)[1])
    # Upper bound Q by slope * P. Use the minimum permissible intermediate
    # voltage to bound the root current and drop the nonnegative series term
    # at the second receiving bus. The resulting voltage lower bound must
    # not exceed its upper limit. Local load is added separately.
    const = (F(grid.slack_voltage_pu) / a / b) ** 2 - F(grid.voltage_max_pu) ** 2
    linear = 2 * ((r + x * slope) / b**2 + R + X * slope)
    quad = (r * r + x * x) / (b * F(grid.voltage_min_pu) * target) ** 2
    return const, linear, quad, R, X, F(grid.base_mva)


@lru_cache(maxsize=16384)
def necessary_mw(coef, p_load, q_load):
    c, b, a, r, x, s = coef
    c += 2 * (r * F(p_load) + x * F(q_load)) / s
    if c <= 0:
        return 0.0
    den = b + F(sqrt_bounds(b * b + 4 * a * c)[1])
    if den == 0:
        raise ValueError("positive intercept with no voltage relief")
    return lower(2 * c * s / den)


def identity_error(grid, i, j, flow, p_load, q_load):
    line, tr = grid.branches[i], grid.branches[j]
    s = grid.base_mva
    p, q = flow.receiving_p_mw[i] / s, flow.receiving_q_mvar[i] / s
    v = flow.voltage_pu[line.child]
    first = (
        (grid.slack_voltage_pu / line.tap) ** 2
        - 2 * (line.r_pu * p + line.x_pu * q)
        - (line.r_pu**2 + line.x_pu**2) * (p * p + q * q) / v**2
    )
    u, w = p - p_load / s, q - q_load / s
    second = (
        (v / tr.tap) ** 2
        - 2 * (tr.r_pu * u + tr.x_pu * w)
        + (tr.r_pu**2 + tr.x_pu**2) * (u * u + w * w) * (tr.tap / v) ** 2
    )
    return max(abs(v * v - first), abs(flow.voltage_pu[tr.child] ** 2 - second))


def run(plan, archive, audit, limit):
    doc = json.loads(audit.read_bytes())
    raw = plan.read_bytes()
    if sha256(raw).hexdigest() != doc["plan_sha256"]:
        raise ValueError("plan mismatch")
    domain = UnifiedDomain.model_validate(json.loads(raw)["domain"])
    g = domain.network
    axes = [g.buses.index(r.bus) for r in domain.devices.resources]
    pairs = {(i, j): coefficients(g, i, j, limit) for i, j in candidates(domain)}
    if not pairs or not doc["minutes"]:
        raise ValueError("no eligible chain or samples")
    rows = {ij: [] for ij in pairs}
    h = sha256()
    for_minute = doc["minutes"]
    with gzip.open(archive, "rb") as src:
        for k in range(for_minute):
            raw = src.readline()
            h.update(raw)
            step = SingleNativeMinute.model_validate_json(raw).step
            trace = step.simulation
            if (
                k != step.step
                or trace.external.bus_ids != g.buses
                or len(trace.device.samples) != 61
                or trace.device.step_seconds != 1
            ):
                raise ValueError("unexpected clock or network")
            for x, sample in zip(
                trace.external.samples[:-1], trace.device.samples[:-1], strict=True
            ):
                p, q = list(x.load_p_mw), list(x.load_q_mvar)
                for node, pv, qv in zip(
                    axes, sample.state.p_mw, sample.state.q_mvar, strict=True
                ):
                    p[node] -= pv
                    q[node] -= qv
                flow = radial_point_observation(
                    g, tuple(p), tuple(q), branch_powers=True
                )
                for (i, j), coef in pairs.items():
                    m = g.branches[i].child
                    need = necessary_mw(coef, p[m], q[m])
                    actual = flow.receiving_p_mw[i]
                    reactive = flow.receiving_q_mvar[i]
                    err = identity_error(g, i, j, flow, p[m], q[m])
                    warning = actual < float(limit) * hypot(actual, reactive)
                    if err > 1e-8 or (actual + 1e-9 < need and not warning):
                        raise ValueError(
                            "observed AC identity or necessary condition mismatch"
                        )
                    rows[i, j].append((need, actual, warning, err))
            if (k + 1) % 120 == 0:
                print(k + 1, flush=True)
    if h.hexdigest() != doc["archive_decoded_sha256"]:
        raise ValueError("archive mismatch")
    result = {}
    for (i, j), series in rows.items():
        need, actual, warnings, err = zip(*series, strict=True)
        shortfall = [max(0.0, a - b) for a, b in zip(need, actual, strict=True)]
        result[g.buses[g.branches[i].child]] = dict(
            root=i,
            downstream=j,
            minimum_required_range_mw=(min(need), max(need)),
            samples=len(need),
            below_floor=sum(v > 1e-9 for v in shortfall),
            original_warnings=sum(warnings),
            sum_positive_gaps_mwh=fsum(shortfall) / 3600,
            maximum_gap_mw=max(shortfall),
            max_identity_error_pu_squared=max(err),
            first_gap_second=next(
                (k for k, v in enumerate(shortfall) if v > 1e-9), None
            ),
            import_mwh=fsum(max(0.0, v) for v in actual) / 3600,
        )
    return dict(
        scope="fixed_slack_taps_local_load_instantaneous_pf_diagnostic",
        threshold=str(limit),
        source=source_digest(),
        archive_decoded=h.hexdigest(),
        plan_sha256=doc["plan_sha256"],
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        chains=result,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plan", "archive", "audit", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--threshold", type=F, default=F(9, 10))
    args = parser.parse_args()
    report = run(args.plan, args.archive, args.audit, args.threshold)
    with args.output.open("x", encoding="utf8") as fd:
        json.dump(report, fd, indent=2, allow_nan=False)
