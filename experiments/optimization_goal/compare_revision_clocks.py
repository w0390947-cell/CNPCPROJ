"""Identify changes in physical output and real-time admission on matched native days."""

import argparse
from collections import Counter
from gzip import open as gzip_open
from hashlib import file_digest, sha256
import json
from pathlib import Path


def check_archive(path):
    report = json.loads(path.read_bytes())
    archive = path.with_suffix(".native-steps.jsonl.gz")
    with archive.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != report["native_continuation"]["archive"]["sha256"]:
            raise ValueError("native archive changed")
    return report, archive


def compare(first, second):
    a, older = check_archive(first)
    b, newer = check_archive(second)
    if any(a[k] != b[k] for k in ("case_sha256", "request_sha256", "plan_sha256")):
        raise ValueError("inputs differ")
    changes = []
    changed_p = []
    hist = [Counter(), Counter()]
    elapsed = [[], []]
    reasons = [Counter(), Counter()]
    with gzip_open(older) as left, gzip_open(newer) as right:
        count = 0
        for minute, pair in enumerate(zip(left, right, strict=True)):
            x, y = [json.loads(raw)["step"] for raw in pair]
            if (x["step"] != minute or y["step"] != minute or x["command"] != y["command"]
                    or x["simulation"]["external"] != y["simulation"]["external"]):
                raise ValueError(f"different dispatch or input at {minute}")
            if x["simulation"]["device"] != y["simulation"]["device"]:
                changed_p.append(minute)
            for old, new in zip(x["renewable_revisions"], y["renewable_revisions"], strict=True):
                if old["slot"] != new["slot"]:
                    raise ValueError("inconsistent decision clock")
                duration = old["slot"]["release_second"] - old["slot"]["observed_second"]
                for i, r in enumerate((old, new)):
                    hist[i][r["status"]] += 1
                    elapsed[i].append(r["elapsed_seconds"])
                    if r["status"] != "adopted":
                        reasons[i][r["reason"]] += 1
                    if r["status"] == "adopted" and r["elapsed_seconds"] > duration:
                        raise ValueError("adopted a late revision")
                if old["status"] != new["status"]:
                    changes.append({"minute": minute, "slot": old["slot"],
                                    "decisions": [[r[k] for k in ("status", "elapsed_seconds", "reason")]
                                                  for r in (old, new)]})
            count += 1
    if count != a["point_bill"]["requested_minutes"] or count != b["point_bill"]["requested_minutes"]:
        raise ValueError("partial archive")
    return {"minutes": count, "changed_device_trace_minutes": changed_p,
            "decisions": hist, "reasons": reasons, "changed_decisions": changes,
            "max_elapsed_s": [max(times) for times in elapsed],
            "source_sha256": [r["code_sha256"] for r in (a, b)],
            "archive_sha256": [r["native_continuation"]["archive"]["sha256"] for r in (a, b)],
            "script_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("older", "newer", "output"):
        parser.add_argument(k, type=Path)
    args = parser.parse_args()
    data = compare(args.older, args.newer)
    with args.output.open("x", encoding="utf8") as out:
        json.dump(data, out, ensure_ascii=False, allow_nan=False, indent=2)


if __name__ == "__main__":
    main()
