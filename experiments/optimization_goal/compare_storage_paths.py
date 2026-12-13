"""Independently pair native storage instructions and second-level states against retained data."""

import argparse
import gzip
import json
from hashlib import file_digest, sha256
from itertools import islice
from math import fsum
from pathlib import Path


def state_map(states, sites):
    if len(states) != len(sites):
        raise ValueError("regional count mismatch")
    return {
        f"{r}/{key}": v
        for r, s in zip(sites, states, strict=True)
        for key, v in s["storage_energy_mwh"].items()
    }


def compare(path, reference, reference_start=0):
    raw = path.read_bytes()
    info = json.loads(raw)
    start, stop = info["minutes"]
    size = stop - start
    audit = path.with_name(path.stem + "-audit.json").read_bytes()
    proof = json.loads(audit)
    header = path.with_suffix(".continuation.json").read_bytes()
    if (
        size <= 0
        or sha256(raw).hexdigest() != proof["rolling_report_sha256"]
        or info["source_sha256"] != proof["producer_source_sha256"]
        or sha256(header).hexdigest() != info["continuation_sha256"]
        or info["actual"] != proof["objective_metrics"]
        or size != proof["metered_minutes"]
        or size != info["replayed_minutes"]
    ):
        raise ValueError("unmatched rolling evidence")
    metadata = json.loads(header)
    domain = metadata["domain"]
    plan = metadata["initial_continuation"]
    regions = domain["regions"]
    sites = [r["region"] for r in regions]
    indices = {
        (i, j): f"{sites[i]}/{device['resource_id']}"
        for i, r in enumerate(regions)
        for j, device in enumerate(r["devices"]["resources"])
        if device["kind"] == "storage"
    }
    if not indices or len(set(indices.values())) != len(indices):
        raise ValueError("missing or duplicate storage")
    changes = {
        name: dict(command_minutes=[], max_p_mw=0.0, max_energy_mwh=0.0, seconds=0)
        for name in indices.values()
    }
    archive = path.with_name(info["native_archive"]["file"])
    with archive.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    if digest != proof["archive_sha256"] or digest != info["native_archive"]["sha256"]:
        raise ValueError("archive changed")
    reference_hash = sha256()
    if not 0 <= reference_start <= start:
        raise ValueError("reference does not include opening")
    generation = {}
    ends = []
    previous = None
    with gzip.open(archive, "rb") as active, gzip.open(reference, "rb") as orig:
        for t, line in enumerate(
            islice(orig, start - reference_start, stop - reference_start + 1)
        ):
            reference_hash.update(line)
            if t == size:
                break
            a = json.loads(line)
            b = json.loads(active.readline())
            if (
                a["minute"] != start + t
                or b["minute"] != t
                or a["commands"] != plan["commands"][t]
                or a["observed"] != b["observed"]
            ):
                raise ValueError("mismatched reference, clock or observation")
            before = (a["before"], b["before"])
            if previous is None:
                if before[0] != before[1]:
                    raise ValueError("different opening")
                opening = state_map(a["before"], sites)
                if set(opening) != set(changes):
                    raise ValueError("opening excludes storage")
            elif before != previous:
                raise ValueError("state gap")
            previous = (a["after"], b["after"])
            for region, left, right in zip(
                regions, a["simulation"], b["simulation"], strict=True
            ):
                x, y = left["external"].copy(), right["external"].copy()
                if (
                    x.pop("start_second") != 60 * (start + t)
                    or y.pop("start_second") != 60 * t
                    or x != y
                ):
                    raise ValueError("unmatched weather")
                before_samples = left["device"]["samples"]
                after_samples = right["device"]["samples"]
                if len(before_samples) != 61 or len(after_samples) != 61:
                    raise ValueError("resource path gap")
                for j, device in enumerate(region["devices"]["resources"]):
                    name = region["region"] + "/" + device["kind"]
                    delta = fsum(
                        u["state"]["p_mw"][j] - v["state"]["p_mw"][j]
                        for u, v in zip(
                            after_samples[:-1], before_samples[:-1], strict=True
                        )
                    )
                    generation.setdefault(name, []).append(delta / 3.6)
            for (i, j), name in indices.items():
                key = regions[i]["devices"]["resources"][j]["resource_id"]
                rec = changes[name]
                if a["commands"][i]["p_mw"][j] != b["commands"][i]["p_mw"][j]:
                    rec["command_minutes"].append(t + start)
                traces = []
                for row in (a, b):
                    samples = row["simulation"][i]["device"]["samples"]
                    if (
                        len(samples) != 61
                        or samples[0]["state"] != row["before"][i]
                        or samples[-1]["state"] != row["after"][i]
                    ):
                        raise ValueError("state path mismatch")
                    traces.append(samples)
                for sec, (x, y) in enumerate(zip(*traces, strict=True)):
                    if x["elapsed_seconds"] != sec or y["elapsed_seconds"] != sec:
                        raise ValueError("second gap")
                    p, q = x["state"], y["state"]
                    rec["max_p_mw"] = max(
                        rec["max_p_mw"], abs(p["p_mw"][j] - q["p_mw"][j])
                    )
                    rec["max_energy_mwh"] = max(
                        rec["max_energy_mwh"],
                        abs(
                            p["storage_energy_mwh"][key] - q["storage_energy_mwh"][key]
                        ),
                    )
                    rec["seconds"] += int(sec != 0)
            left, right = (state_map(states, sites) for states in previous)
            if set(left) != set(changes) or set(right) != set(changes):
                raise ValueError("missing inventory")
            ends.append(
                dict(
                    minute=start + t + 1,
                    baseline=left,
                    actual=right,
                    delta_total_mwh=fsum(right[n] - left[n] for n in changes),
                    equal=left == right,
                    all_devices_equal=previous[0] == previous[1],
                )
            )
        if (
            len(ends) != size
            or active.read(1)
            or reference_hash.hexdigest() != info["input_sha256"]
        ):
            raise ValueError("reference digest or coverage mismatch")
    return dict(
        source=info["source_sha256"],
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
        audit=sha256(audit).hexdigest(),
        reference=reference_hash.hexdigest(),
        minutes=[start, stop],
        opening=opening,
        injection_delta_kwh={name: fsum(series) for name, series in generation.items()},
        devices=changes,
        ends=ends,
        terminal_equal=ends[-1]["equal"],
        identical_path=all(
            not r["command_minutes"] and not r["max_p_mw"] and not r["max_energy_mwh"]
            for r in changes.values()
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("report", "reference", "output"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--reference-start", type=int, default=0)
    args = parser.parse_args()
    result = compare(args.report, args.reference, args.reference_start)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
    print(
        "Equal terminal",
        result["terminal_equal"],
        "identical trajectory",
        result["identical_path"],
    )
