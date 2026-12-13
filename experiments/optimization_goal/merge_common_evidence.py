"""Join native AC intervals and their exact dyadic refinements, rejecting all gaps."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, sqrt_bounds, upper


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def script(name):
    return digest(Path(__file__).with_name(name + ".py"))


def combine(base, refinement, seconds):
    if not base["exact_return"]:
        raise ValueError("device mismatch")
    rows = list(base["windows"])
    covered = [t for w in rows for t in range(w["start"], w["start"] + w["width"])]
    missing = base["unproven"]
    if (
        len(covered) != base["certified"]
        or any(w["width"] <= 0 for w in rows)
        or sorted(covered + list(map(int, missing))) != list(range(seconds))
    ):
        raise ValueError("clock gap or overlap")
    parts = {}
    if refinement:
        if (
            refinement["unproven"]
            or not refinement["exact_return"]
            or refinement["certified_seconds"] != seconds
        ):
            raise ValueError("unresolved refinement")
        parts = refinement["partitions"]
    if parts.keys() != missing.keys():
        raise ValueError("mismatched refinement")
    for children in parts.values():
        if (
            any("reason" in s or not s["width"] > 0 for s in children)
            or sum(F(s["width"]) for s in children) != 1
        ):
            raise ValueError("incomplete subdivision")
        rows.extend(children)
    exchanges = base["certified_exchange_only"]
    if (
        not exchanges
        or "joint" not in exchanges
        or any(
            s["exchange"].keys() != exchanges.keys()
            for group in parts.values()
            for s in group
        )
    ):
        raise ValueError("inconsistent exchange keys")
    if any(
        w["receiving_lower"].keys() != rows[0]["receiving_lower"].keys() for w in rows
    ):
        raise ValueError("inconsistent receiving terminals")
    integrated = {}
    for key, totals in exchanges.items():
        p = F(totals["import_lower_mwh"])
        q = F(totals["absolute_q_upper_mvarh"])
        if totals["receiving_unproven_intervals"]:
            raise ValueError("unverified receiving direction")
        for group in parts.values():
            for sub in group:
                dt = F(sub["width"]) / 3600
                active, lo, hi = map(F, sub["exchange"][key])
                if active < 0 or lo > hi:
                    raise ValueError("invalid exchange enclosure")
                p += active * dt
                q += max(abs(lo), abs(hi)) * dt
        integrated[key] = dict(
            import_lower_mwh=lower(p),
            absolute_q_upper_mvarh=upper(q),
            pf_lower=lower(p / sqrt_bounds(p * p + q * q)[1]) if p else None,
        )
    return dict(
        seconds=seconds,
        refined_seconds=len(parts),
        exact_return=True,
        minimum=min(r["minimum"] for r in rows),
        maximum=max(r["maximum"] for r in rows),
        loading=max(r["loading"] for r in rows),
        receiving_lower={
            k: min(w["receiving_lower"][k] for w in rows)
            for k in rows[0]["receiving_lower"]
        },
        integrated=integrated,
    )


def validate(plan_path, audit_path, refine_path=None):
    plan = json.loads(plan_path.read_bytes())
    audit = json.loads(audit_path.read_bytes())
    if (
        digest(plan_path) != audit["input_sha256"]
        or not plan["exact_device_return"]
        or plan["source"] != audit["source"]
        or audit["source"] != source_digest()
        or script("audit_common_svg") != audit["script"]
        or script("common_supply_svg") != plan["scripts"]["common_supply_svg"]
        or any(script(k) != h for k, h in plan["scripts"].items())
        or any(r["response"]["issues"] for r in plan["records"])
    ):
        raise ValueError("unbound plan or unresolved point")
    binding = {p.as_posix(): digest(p) for p in (plan_path, audit_path)}
    refinement = None
    if refine_path:
        refinement = json.loads(refine_path.read_bytes())
        if (
            refinement["source"] != audit["source"]
            or refinement["original_sha256"] != digest(audit_path)
            or script("refine_common_supply") != refinement["script"]
        ):
            raise ValueError("unbound refinement")
        binding[refine_path.as_posix()] = digest(refine_path)
    result = combine(audit, refinement, 60 * len(plan["commands"]))
    return dict(
        **result, capture=plan["capture"], profile=plan["profile"], inputs=binding
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pair", action="append", nargs="+", type=Path, required=True)
    args = parser.parse_args()
    results = [validate(*paths) for paths in args.pair]
    if len({(row["capture"], tuple(row["profile"])) for row in results}) != len(
        results
    ):
        parser.error("repeated case")
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(
            dict(
                script=digest(Path(__file__)),
                source=source_digest(),
                results=results,
                scope="synthetic_common_supply_separate_scenarios",
            ),
            stream,
            indent=2,
            allow_nan=False,
        )
