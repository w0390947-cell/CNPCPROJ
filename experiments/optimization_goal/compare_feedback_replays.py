"""Pair independently metered full days to distinguish dispatch and subminute feedback changes."""

import argparse
import gzip
import json
from collections import Counter
from hashlib import sha256
from math import fsum
from pathlib import Path

import numpy as np
from pydantic_core import from_json


def summary(rows):
    if not rows:
        return {}
    return dict(
        count=len(rows),
        p50=float(np.median(rows)),
        p95=float(np.quantile(rows, 0.95)),
        maximum=max(rows),
        over_two_seconds=sum(x > 2 for x in rows),
    )


def command_differences(a, b):
    return {
        key: {
            str(j): y - x
            for j, (x, y) in enumerate(zip(a[key], b[key], strict=True))
            if y != x
        }
        for key in ("p_mw", "q_mvar")
        if a[key] != b[key]
    }


def pair_day(archives, audits, plans):
    checks = [json.loads(p.read_bytes()) for p in audits]
    minutes = checks[0]["minutes"]
    published = []
    for plan, proof in zip(plans, checks, strict=True):
        raw = plan.read_bytes()
        if sha256(raw).hexdigest() != proof["plan_sha256"]:
            raise ValueError("plan mismatch")
        commands = json.loads(raw)["domain"]["finite_backup"]["commands"]
        if len(commands) != minutes:
            raise ValueError("plan clock mismatch")
        published.append(commands)
    commanded = {}
    scheduled = {}
    if any(
        c["minutes"] != minutes
        or c["matched_external_minutes"] != minutes
        or c["recorded_certified_intervals"] != 60 * minutes
        or c["point_bill"]["full_period_purchased_mwh"] is None
        for c in checks
    ):
        raise ValueError("requires independent complete native metering")
    digest = [sha256(), sha256()]
    timing = [[], []]
    retained = [Counter(), Counter()]
    statuses = Counter()
    changed = {}
    energy = []
    endpoint_deltas = {}
    previous = None
    slot_count_changes = []
    with gzip.open(archives[0], "rb") as ref, gzip.open(archives[1], "rb") as actual:
        for k in range(minutes):
            raw = ref.readline(), actual.readline()
            for h, b in zip(digest, raw, strict=True):
                h.update(b)
            a, b = [from_json(row)["step"] for row in raw]
            left, right = a["simulation"], b["simulation"]
            if (
                a["step"] != k
                or b["step"] != k
                or left["external"] != right["external"]
                or (k == 0 and a["before"] != b["before"])
                or (k and previous != (a["before"], b["before"]))
            ):
                raise ValueError(f"minute schedule, input or endpoint mismatch at {k}")
            if a["command"] != b["command"]:
                commanded[k] = command_differences(a["command"], b["command"])
            if published[0][k] != published[1][k]:
                scheduled[k] = command_differences(published[0][k], published[1][k])
            previous = a["after"], b["after"]
            if a["after"] != b["after"]:
                endpoint_deltas[k] = {
                    axis: max(
                        abs(x - y)
                        for x, y in zip(a["after"][axis], b["after"][axis], strict=True)
                    )
                    for axis in ("p_mw", "q_mvar")
                }
                endpoint_deltas[k]["storage_mwh"] = max(
                    (
                        abs(value - b["after"]["storage_energy_mwh"][key])
                        for key, value in a["after"]["storage_energy_mwh"].items()
                    ),
                    default=0.0,
                )
            revision_changes = []
            slots = []
            for i, record in enumerate((a, b)):
                data = {}
                # UnifiedStep omits empty revision tuples. Verify both totals below.
                for row in record.get("renewable_revisions", ()):
                    release = row["slot"]["release_second"]
                    if release in data:
                        raise ValueError("duplicate revision slot")
                    data[release] = row
                    timing[i].append(row["elapsed_seconds"])
                    if row["status"] == "retained":
                        retained[i][row["reason"]] += 1
                slots.append(data)
            if slots[0].keys() != slots[1].keys():
                slot_count_changes.append(k)
            for t in sorted(slots[0].keys() | slots[1].keys()):
                if t not in slots[0] or t not in slots[1]:
                    revision_changes.append(
                        [t, "old_only" if t in slots[0] else "new_only"]
                    )
                    continue
                first, second = slots[0][t], slots[1][t]
                if first["slot"] != second["slot"]:
                    raise ValueError("revision clocks differ")
                key = first["status"] + "/" + second["status"]
                statuses[key] += 1
                if (
                    first["status"] != second["status"]
                    or first["schedule"] != second["schedule"]
                ):
                    revision_changes.append([first["slot"]["release_second"], key])
            x, y = left["device"]["samples"], right["device"]["samples"]
            if len(x) != 61 or len(y) != 61:
                raise ValueError("missing sample")
            if x != y or revision_changes:
                seconds = []
                differences = []
                for t, (u, v) in enumerate(zip(x, y, strict=True)):
                    if u != v:
                        if u["elapsed_seconds"] != v["elapsed_seconds"]:
                            raise ValueError("inconsistent sample clocks")
                        if t == 60:
                            continue
                        seconds.append(t)
                        differences.append(
                            fsum(v["state"]["p_mw"]) - fsum(u["state"]["p_mw"])
                        )
                delta = fsum(differences) / 3600
                energy.append(delta)
                changed[k] = dict(
                    slots=revision_changes,
                    changed_samples=seconds,
                    injection_delta_mwh=delta,
                )
        if ref.read(1) or actual.read(1):
            raise ValueError("archive longer than reported")
    import_delta = (
        checks[1]["point_bill"]["full_period_purchased_mwh"]
        - checks[0]["point_bill"]["full_period_purchased_mwh"]
    )
    if any(
        len(t) != c["adopted_renewable_revisions"] + c["retained_renewable_revisions"]
        for t, c in zip(timing, checks, strict=True)
    ):
        raise ValueError("feedback slot count differs from independent metering")
    if any(
        d.hexdigest() != c["archive_decoded_sha256"]
        or sum(counter.values()) != c["retained_renewable_revisions"]
        for d, c, counter in zip(digest, checks, retained, strict=True)
    ):
        raise ValueError("audit digest or feedback count mismatch")
    return dict(
        scope="paired_full_days_equal_initial_state_external_series",
        published_deltas=scheduled,
        command_deltas=commanded,
        slot_count_changes=slot_count_changes,
        endpoint_deltas=endpoint_deltas,
        minutes=minutes,
        archive_hashes=[d.hexdigest() for d in digest],
        audit_hashes=[sha256(p.read_bytes()).hexdigest() for p in audits],
        timings=[summary(t) for t in timing],
        retained=retained,
        states=statuses,
        changes=changed,
        changed_sample_count=sum(len(r["changed_samples"]) for r in changed.values()),
        gross_injection_delta_mwh=fsum(energy),
        import_delta_mwh=import_delta,
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plans", nargs=2, type=Path, required=True)
    for item in ("old", "new", "old_audit", "new_audit", "out"):
        parser.add_argument(item, type=Path)
    args = parser.parse_args()
    result = pair_day(
        (args.old, args.new), (args.old_audit, args.new_audit), args.plans
    )
    with args.out.open("x", encoding="utf8") as out:
        json.dump(result, out, indent=2, ensure_ascii=False, allow_nan=False)
