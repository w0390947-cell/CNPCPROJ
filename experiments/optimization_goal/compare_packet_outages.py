"""Pair original measured feedback and explicitly late releases without changing weather."""

import argparse
import json
from hashlib import sha256
from pathlib import Path


def metrics(report):
    results = report["corrected"]
    steps = results["steps"]
    opened = report["adopted_packet_start_minutes"]
    n = report["requested_window_minutes"]
    if (
        results["status"] != "passed"
        or len(steps) != n
        or n % 2
        or opened != [report["absolute_start_minute"] + k for k in range(0, n, 2)]
        or report["corrected_bill"]["metered_minutes"] != n
    ):
        raise ValueError("incomplete measured response")
    last = results["initial"]
    requested = set(report["injected_missed_releases"])
    slots = {}
    floor = {}
    for i, s in enumerate(steps):
        sim = s["simulation"]
        if (
            s["step"] != i
            or s["before"] != last
            or s["external_continuation"] != "certified"
            or len(sim["interval_certified"]) != 60
            or not all(sim["interval_certified"])
            or sim["device"]["samples"][0]["state"] != s["before"]
            or sim["device"]["samples"][-1]["state"] != s["after"]
        ):
            raise ValueError("missing continuous evidence or state gap")
        for branch in results["domain"]["finite_backup"]["required_receiving_branches"]:
            lower = sim["feeder_receiving_lower_mw"][str(branch)]
            if lower < 0:
                raise ValueError("unverified receiving direction")
            floor[branch] = min(floor.get(branch, lower), lower)
        last = s["after"]
        for r in s["renewable_revisions"]:
            t = (i // 2) * 120 + r["slot"]["release_second"]
            elapsed = r["elapsed_seconds"]
            if (
                t in slots
                or t // 60 != i
                or r["slot"]["release_second"] - r["slot"]["observed_second"] != 2
                or (r["status"] == "adopted" and elapsed > 2)
                or (
                    t in requested
                    and (
                        r["status"] != "retained"
                        or elapsed <= 2
                        or r.get("schedule") is not None
                    )
                )
            ):
                raise ValueError("release time or deadline rule violated")
            slots[t] = r["status"]
    if not floor or not requested <= slots.keys() or len(slots) != 3 * n:
        raise ValueError("missing packet events")
    return dict(
        slots=slots,
        floor=floor,
        seconds=60 * n,
        energy_mwh=report["corrected_bill"]["full_period_purchased_mwh"],
        cost_cny=report["corrected_bill"]["full_period_cost_cny"],
    )


def compare(original, disturbed):
    raw = [p.read_bytes() for p in (original, disturbed)]
    a, b = map(json.loads, raw)
    for key in (
        "absolute_start_minute",
        "runtime_versions",
        "requested_window_minutes",
        "plan_sha256",
        "case_sha256",
        "source_sha256",
        "request_sha256",
        "experiment_sha256",
        "optimizer_sha256",
        "reference",
        "reference_bill",
    ):
        if a[key] != b[key]:
            raise ValueError("different baseline: " + key)
    if a["injected_missed_releases"] or not b["injected_missed_releases"]:
        raise ValueError("need one undisturbed reference and one outage")
    x, y = metrics(a), metrics(b)
    if x["slots"].keys() != y["slots"].keys():
        raise ValueError("inconsistent release clock")
    equal = []
    for i, (s, t) in enumerate(
        zip(a["corrected"]["steps"], b["corrected"]["steps"], strict=True)
    ):
        if (
            s["command"] != t["command"]
            or s["simulation"]["external"] != t["simulation"]["external"]
            or (
                not i
                and (
                    s["before"] != t["before"]
                    or s["renewable_packet_admission"]
                    != t["renewable_packet_admission"]
                )
            )
        ):
            raise ValueError(
                "different opening packet, minute command or external data"
            )
        equal.append(s["after"] == t["after"])
    return dict(
        scope="paired_revision_deadline_injection",
        hashes=[sha256(r).hexdigest() for r in raw],
        start=a["absolute_start_minute"],
        reference=x,
        outage=y,
        requested=b["injected_missed_releases"],
        equal_endpoints=equal,
        extra_mwh=y["energy_mwh"] - x["energy_mwh"],
        extra_cny=y["cost_cny"] - x["cost_cny"],
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("reference", "disturbed", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    report = compare(args.reference, args.disturbed)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(report, f, allow_nan=False, indent=2)
