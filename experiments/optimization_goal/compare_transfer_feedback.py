"""Integrate both station directions and every PCC from paired hypothetical supply runs."""

import argparse
import json
from hashlib import sha256
from math import fsum, hypot, isfinite
from pathlib import Path


def stats(power):
    delivered = fsum(max(p, 0) for p, _ in power)
    sent = fsum(max(-p, 0) for p, _ in power)
    reactive = fsum(abs(q) for _, q in power)
    apparent = hypot(delivered, reactive)
    return {"import_mwh": delivered / 3600, "export_mwh": sent / 3600, "absolute_q_mvarh": reactive / 3600,
            "cumulative_pf": delivered / apparent if apparent else None}


def integrate(item, minutes):
    rows = item["seconds"]
    if (len(rows) != 60 * minutes or len(item["commands_endpoint_q"]) != minutes
            or not rows or not rows[0]):
        raise ValueError("incomplete trajectory")
    components = []
    tie = None
    warnings = []
    for series in zip(*rows, strict=True):
        if any(not isfinite(v[key]) for v in series for key in ("p", "q", "dp", "dv", "loss")):
            raise ValueError("nonfinite evidence")
        if any(v["dp"] >= 1e-6 or v["dv"] >= 1e-7 for v in series):
            raise ValueError("numerical cross-check failed")
        if any(v["donor_import"] is not None for v in series):
            if tie is not None:
                raise ValueError("ambiguous transfer terminal")
            tie = {key: {
                "import_mwh": fsum(max(0., v[key]) for v in series) / 3600,
                "export_mwh": fsum(max(0., -v[key]) for v in series) / 3600,
            } for key in ("donor_import", "receiver_import")}
            if any(v["donor_import"] + v["receiver_import"] > 1e-8 for v in series):
                raise ValueError("negative transfer line loss")
        flagged = [i for i, v in enumerate(series) if v["pf_warning"]]
        warnings.extend(flagged)
        components.append({
            **stats([(v["p"], v["q"]) for v in series]),
            "pf_warning_samples": len(flagged), "last_warning_offset": max(flagged, default=None),
            "other_violation_samples": sum(v["other_violation"] for v in series),
            "min_v": min(v["min_v"] for v in series), "max_v": max(v["max_v"] for v in series),
            "max_loading": max(v["max_loading"] for v in series),
            "max_power_error": max(v["dp"] for v in series), "max_voltage_error": max(v["dv"] for v in series),
        })
    if tie is None:
        raise ValueError("no transfer observations")
    return {"components": components, "tie": tie,
            "warning_seconds": len(set(warnings)), "component_warnings": len(warnings),
            "loss_mwh": fsum(v["loss"] for row in rows for v in row) / 3600}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("report", "reference", "candidate", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    files = {name: getattr(args, name).read_bytes() for name in ("report", "reference", "candidate")}
    digests = {name: sha256(raw).hexdigest() for name, raw in files.items()}
    report, ref, cand = [json.loads(raw) for raw in files.values()]
    if (
        ref["report_sha256"] != digests["report"] or cand["report_sha256"] != digests["report"]
        or ref["source_sha256"] != cand["source_sha256"] or ref.get("joint") or not cand["joint"]
        or not ref["runs"] or ref["runs"].keys() != cand["runs"].keys()
    ):
        raise ValueError("different inputs or missing joint control")
    minutes = len(next(iter(ref["runs"].values()))["commands_endpoint_q"])
    if not 0 < minutes <= report["replayed_minutes"]:
        raise ValueError("invalid paired clock")
    pairs = {}
    for k, first in ref["runs"].items():
        second = cand["runs"][k]
        if first["seconds"][0] != second["seconds"][0]:
            raise ValueError("opening state mismatch")
        pairs[k] = {"reference": integrate(first, minutes), "candidate": integrate(second, minutes)}
    with args.output.open("x", encoding="utf8") as out:
        json.dump({"digests": digests, "start_minute": report["minutes"][0], "minutes": minutes, "pairs": pairs,
                   "comparison_sha256": sha256(Path(__file__).read_bytes()).hexdigest()}, out, allow_nan=False, indent=2)


if __name__ == "__main__":
    main()
