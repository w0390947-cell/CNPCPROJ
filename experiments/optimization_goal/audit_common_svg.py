"""Certify common-slack voltage ranges and every regional root on recorded SVG trajectories."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import (
    certify_sampled_ac_window,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import sample_device_path
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at

from .audit_cluster_exchange_request import read_evidence
from .audit_cluster_native_pcc import ExchangeBounds
from .common_supply_exchange import merge
from .continuous_supply import exact_net


def enclosed(values):
    return tuple(PowerInterval(low=lower(v), high=upper(v)) for v in values)


def supply(grid, bounds):
    return grid.model_copy(
        update={
            "slack_voltage_pu": (bounds.low + bounds.high) / 2,
            "slack_voltage_bounds_pu": bounds,
        }
    )


def check(grid, axes, regions, rows):
    bounds = PowerInterval(
        low=min(s for s, _, _ in rows), high=max(s for s, _, _ in rows)
    )
    network = supply(grid, bounds)
    _, ps, qs = zip(*rows, strict=True)
    proof = certify_sampled_ac_window(network, ps, qs)
    if not proof.certified:
        return None, "common " + proof.reason
    evidence = {"joint": proof}
    watched = [0]
    for r, (ids, start) in zip(regions, axes, strict=True):
        regional = supply(r.network, proof.voltage_bounds[1])
        rp, rq = (
            tuple(tuple(row[i] for i in ids) for row in axis) for axis in (ps, qs)
        )
        item = certify_sampled_ac_window(regional, rp, rq)
        if not item.certified:
            return None, r.region + " " + item.reason
        evidence[r.region] = item
        watched.extend(start + i for i in r.required_receiving_branches)
    hull = tuple(
        PowerInterval(low=min(x.low for x in axis), high=max(x.high for x in axis))
        for axis in zip(*ps, strict=True)
    )
    lo, hi = (ps[0], ps[1]) if len(ps) == 2 else (hull, hull)
    receiving = receiving_active_lower_bounds(
        network, lo, hi, proof.branch_current_pu_bounds
    )
    floors = {i: receiving[i] for i in watched}
    if min(floors.values()) < 0:
        return None, "feeder direction"
    return (evidence, floors), ""


def audit(path, capture):
    raw = path.read_bytes()
    data = json.loads(raw)
    if data["source"] != source_digest() or "failed_minute" in data:
        raise ValueError("incomplete or unbound record")
    ref = read_evidence(capture, data["capture"])
    grid, axes = merge(ref.domain, 0.12, 1.0)
    regions = ref.domain.regions
    states = ref.steps[0].before
    records = iter(data["records"])
    windows = []
    unproven = {}
    exchanges = {}

    def verify(rows, start):
        answer, why = check(grid, axes, regions, rows)
        width = len(rows) - 1
        if answer is None:
            if width == 1:
                unproven[start] = why
                return
            mid = width // 2
            verify(rows[: mid + 1], start)
            verify(rows[mid:], start + mid)
            return
        evidence, floors = answer
        joint = evidence["joint"]
        windows.append(
            dict(
                start=start,
                width=width,
                minimum=min(v.low for v in joint.voltage_bounds),
                maximum=max(v.high for v in joint.voltage_bounds),
                loading=max(
                    upper(F(s) / F(b.rating_mva))
                    for s, b in zip(joint.branch_mva_upper, grid.branches, strict=True)
                ),
                receiving_lower=floors,
            )
        )
        for key, proof in evidence.items():
            target = exchanges.setdefault(key, ExchangeBounds())
            for _ in range(width):
                target.add(
                    F(proof.pcc_p_mw.low),
                    F(proof.pcc_q_mvar.low),
                    F(proof.pcc_q_mvar.high),
                )

    for k, (step, row) in enumerate(zip(ref.steps, data["commands"], strict=True)):
        paths = []
        for r, s, c in zip(regions, states, row["commands"], strict=True):
            paths.append(
                sample_device_path(
                    cluster_model_at(r, k), s, TubeCommand.model_validate(c)
                )
            )
        states = tuple(path.samples[-1].state for path in paths)
        rows = []
        for t in range(61):
            rec = next(records)
            profile = data["profile"]
            source = profile[k] + (profile[k + 1] - profile[k]) * t / 60
            if (rec["minute"], rec["second"], rec["source"]) != (k, t, source):
                raise ValueError("incorrect source trajectory")
            pq = [[F(0)] * len(grid.buses) for _ in range(2)]
            for r, (ids, _), path_, trace in zip(
                regions, axes, paths, step.simulation, strict=True
            ):
                state = path_.samples[t].state
                original = trace.device.samples[t].state
                if (
                    state.p_mw != original.p_mw
                    or state.storage_energy_mwh != original.storage_energy_mwh
                    or any(
                        d.kind != "svg" and q != q0
                        for d, q, q0 in zip(
                            r.devices.resources,
                            state.q_mvar,
                            original.q_mvar,
                            strict=True,
                        )
                    )
                ):
                    raise ValueError("changes outside SVG")
                net = exact_net(r, trace.external.samples[t], state)
                for axis, values in zip(pq, net, strict=True):
                    for j, x in zip(ids, values, strict=True):
                        if j == 1 and x:
                            raise ValueError("unexpected injection on merged terminal")
                        axis[j] += x
            rows.append((source, enclosed(pq[0]), enclosed(pq[1])))
        verify(rows, k * 60)
        print(path.stem, k, len(windows), len(unproven), flush=True)
    count = sum(w["width"] for w in windows)
    if next(records, None) is not None or count + len(unproven) != 60 * len(ref.steps):
        raise ValueError("clock gap")
    return dict(
        input_sha256=sha256(raw).hexdigest(),
        source=source_digest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        scope="synthetic_common_supply_affine_native_segments",
        certified=count,
        unproven=unproven,
        windows=windows,
        exact_return=states == ref.steps[-1].after,
        certified_exchange_only={k: v.report() for k, v in exchanges.items()},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True)
    for path in args.reports:
        digest = json.loads(path.read_bytes())["capture"]
        capture = next(
            p
            for p in path.parent.parent.glob("*.horizon-4.safety.json")
            if sha256(p.read_bytes()).hexdigest() == digest
        )
        result = audit(path, capture)
        with (args.output / path.name).open("x", encoding="utf8") as stream:
            json.dump(result, stream, indent=2, allow_nan=False)
