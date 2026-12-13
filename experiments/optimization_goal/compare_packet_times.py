"""Compare unprofiled matched feedback packets, keeping timing out of physical equality."""

import argparse
import json
from hashlib import sha256
from math import isfinite
from pathlib import Path
from statistics import median


def packet(path):
    raw = path.read_bytes()
    trial = json.loads(raw)
    steps = trial["corrected"]["steps"]
    revisions = [r.copy() for step in steps for r in step["renewable_revisions"]]
    if (len(steps) != 2 or len(revisions) != 6 or not trial["measured_feedback_enabled"]
            or trial["injected_expiry_second"] is not None or trial.get("injected_missed_releases")
            or trial["adopted_packet_start_minutes"] != [trial["absolute_start_minute"]]):
        raise ValueError(f"requires a complete measured feedback packet: {path}")
    times = [r.pop("elapsed_seconds") for r in revisions]
    for rev, elapsed in zip(revisions, times, strict=True):
        slot = rev["slot"]
        if (not isfinite(elapsed) or elapsed < 0 or slot["release_second"] - slot["observed_second"] != 2
                or rev["status"] == "adopted" and elapsed > 2):
            raise ValueError("invalid packet timing")
    binding = [trial[k] for k in ("absolute_start_minute", "case_sha256", "plan_sha256",
               "request_sha256", "runtime_versions", "experiment_sha256", "reference_bill")]
    physical = [trial["corrected_bill"], revisions, [
        [step["before"], step["after"], step["command"], step.get("renewable_packet_admission"),
         step["simulation"]]
        for step in steps]]
    return binding, physical, dict(file=path.name, sha256=sha256(raw).hexdigest(),
                                   source=trial["source_sha256"], elapsed=times,
                                   statuses=[r["status"] for r in revisions])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pair", nargs=2, type=Path, action="append", required=True)
    args = parser.parse_args()
    pairs = {}
    for a, b in args.pair:
        ref, first, before = packet(a)
        new, second, after = packet(b)
        if ref != new or ref[0] in pairs:
            raise ValueError("mismatched or duplicated packet")
        pairs[ref[0]] = dict(before=before, after=after, same_physical=first == second)
    metrics = {}
    for key in ("before", "after"):
        if len({pair[key]["source"] for pair in pairs.values()}) != 1:
            raise ValueError("mixed source snapshots")
        times = [t for pair in pairs.values() for t in pair[key]["elapsed"]]
        metrics[key] = dict(n=len(times), total=sum(times), median=median(times), maximum=max(times),
                            over_two=sum(t > 2 for t in times))
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(dict(scope="short_wall_time_trials", metrics=metrics, pairs=pairs,
                       script_sha256=sha256(Path(__file__).read_bytes()).hexdigest()),
                  stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
