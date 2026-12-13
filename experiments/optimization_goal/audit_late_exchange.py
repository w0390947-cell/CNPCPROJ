"""Audit saved revisions without running their optimizer; check the joint and regional AC paths."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path
from math import fsum

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, upper, sqrt_bounds
from oilfield_energy.modules.power_flow.api import (
    certify_sampled_ac_window,
    receiving_active_lower_bounds,
    radial_point_observation,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at

from .audit_cluster_exchange_request import read_evidence
from .continuous_supply import exact_net
from .late_exchange_correction import disturbance, replay


def certify(domain, paths):
    windows = []

    def check(start, stop):
        p, qlo, qhi, top = F(), F(), F(), F()
        floor = []
        reason = ""
        for i, region in enumerate(domain.regions):
            grid = region.network
            ps, qs = zip(*paths[i][start : stop + 1], strict=True)
            result = certify_sampled_ac_window(grid, ps, qs)
            if not result.certified:
                reason = region.region + " " + result.reason
                break
            hull = tuple(
                PowerInterval(
                    low=min(x.low for x in axis), high=max(x.high for x in axis)
                )
                for axis in zip(*ps, strict=True)
            )
            a, b = ps if len(ps) == 2 else (hull, hull)
            receiving = receiving_active_lower_bounds(
                grid, a, b, result.branch_current_pu_bounds
            )
            floor.extend(receiving[j] for j in region.required_receiving_branches)
            p += F(result.pcc_p_mw.low)
            top += F(result.pcc_p_mw.high)
            qlo += F(result.pcc_q_mvar.low)
            qhi += F(result.pcc_q_mvar.high)
        if not reason:
            magnitude = max(abs(qlo), abs(qhi))
            pf = (
                lower(p / sqrt_bounds(p * p + magnitude * magnitude)[1]) if p > 0 else 0
            )
            if (
                min(floor) < 0
                or top > F(domain.import_limit_mw)
                or pf < domain.pf_target
            ):
                reason = "aggregate exchange or feeder direction"
            else:
                windows.append((stop - start, pf, upper(top), min(floor)))
                return
        if stop - start <= 1:
            raise ValueError(f"{reason} unresolved at second {start}")
        mid = (start + stop) // 2
        check(start, mid)
        check(mid, stop)

    check(0, 60)
    if sum(x[0] for x in windows) != 60:
        raise ValueError("coverage gap")
    return dict(
        windows=len(windows),
        pf_min=min(x[1] for x in windows),
        aggregate_upper=max(x[2] for x in windows),
        floor=min(x[3] for x in windows),
    )


def enclosed(axis):
    return tuple(PowerInterval(low=lower(x), high=upper(x)) for x in axis)


def verify(trial, data, case, cut):
    from .screen_tie_transfer import newton

    k = data["opening_offset"]
    a, b = trial.steps[k : k + 2]
    regions = trial.domain.regions
    combo = case["fallback"] | case["changes"]
    if (
        not case["exact_return"]
        or case["failures"]
        or any(
            name not in case["fallback"] or case["fallback"][name][0] != cmds[0]
            for name, cmds in case["changes"].items()
        )
    ):
        raise ValueError("changed opening or failed regional trial")
    endpoints = []
    paths = [[], []]
    errors = []
    consumed = set()
    for i, r in enumerate(regions):
        models = tuple(cluster_model_at(r, k + t) for t in range(2))
        jobs = {}
        for name, cmds in combo.items():
            key, index = name.split("/")
            if key == r.region:
                j = int(index)
                if j in jobs or len(cmds) != 3 or not 0 <= j < len(models[0].resources):
                    raise ValueError("invalid revision axis")
                jobs[j] = tuple(TubeCommand.model_validate(c) for c in cmds)
                consumed.add(name)
        sequences = replay(
            models, jobs, a.before[i], a.commands[i], b.commands[i], b.after[i], cut
        )
        if (
            sequences[0][0] != a.before[i]
            or sequences[0][-1] != sequences[1][0]
            or sequences[1][-1] != b.after[i]
        ):
            raise ValueError("state discontinuity")
        for m, step in enumerate((a, b)):
            rows = []
            for t, (state, external) in enumerate(
                zip(sequences[m], step.simulation[i].external.samples, strict=True)
            ):
                value = disturbance(
                    external, m * 60 + t, case["fraction"], case["shape"]
                )
                if any(
                    d.kind in ("pv", "wind") and state.p_mw[j] > value.available_mw[j]
                    for j, d in enumerate(models[m].resources)
                ):
                    raise ValueError("resource unavailable")
                p, q = exact_net(r, value, state)
                rows.append((enclosed(p), enclosed(q)))
                if t == 60 or (m == 0 and t == cut):
                    ps, qs = tuple(map(float, p)), tuple(map(float, q))
                    flow = radial_point_observation(
                        r.network, ps, qs, branch_powers=True
                    )
                    errors.append(newton(r.network, ps, qs, flow))
                    if m == 0 and t == 60:
                        endpoints.append((flow.pcc_p_mw, flow.pcc_q_mvar))
            paths[m].append(rows)
    if consumed != combo.keys():
        raise ValueError("unknown region in controls")
    measured = [
        fsum(col) - target
        for col, target in zip(
            zip(*endpoints, strict=True), data["target"], strict=True
        )
    ]
    if any(
        abs(v - w) > 1e-8 for v, w in zip(measured, case["revised_error"], strict=True)
    ):
        raise ValueError("exchange measurement differs")
    return dict(
        minutes=[certify(trial.domain, x) for x in paths],
        error=measured,
        newton_calls=len(errors),
        newton_max=list(map(max, zip(*errors, strict=True))),
    )


def audit(path):
    raw = path.read_bytes()
    result = json.loads(raw)
    if result["source"] != source_digest() or any(
        sha256(Path(__file__).with_name(k + ".py").read_bytes()).hexdigest() != digest
        for k, digest in result["scripts"].items()
    ):
        raise ValueError("mismatched scripts")
    evidence = {}
    for key, block in result["rows"].items():
        base = path.parent / key
        source = base.with_suffix(".json").read_bytes()
        if sha256(source).hexdigest() != block["report"]:
            raise ValueError("mismatched request")
        data = json.loads(source)
        trial = read_evidence(base.with_suffix(".safety.json"), data["safety_sha256"])
        seen = set()
        output = []
        for case in block["cases"]:
            identity = (tuple(case["shape"]), case["fraction"])
            if identity in seen or case["fallback"] != block["cases"][0]["fallback"]:
                raise ValueError("duplicated event or different precommitments")
            seen.add(identity)
            record = verify(trial, data, case, result["cut"])
            output.append(record)
            print(key, len(output), record["error"], flush=True)
        evidence[key] = output
    return dict(
        scope="command_replay_and_joint_AC_on_synthetic_load_paths",
        input_sha256=sha256(raw).hexdigest(),
        source=source_digest(),
        scripts={
            k: sha256(Path(__file__).with_name(k + ".py").read_bytes()).hexdigest()
            for k in (
                "audit_late_exchange",
                "screen_tie_transfer",
                "late_exchange_correction",
            )
        },
        evidence=evidence,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = audit(args.file)
    with args.output.open("x", encoding="utf8") as out:
        json.dump(result, out, indent=2, allow_nan=False)
