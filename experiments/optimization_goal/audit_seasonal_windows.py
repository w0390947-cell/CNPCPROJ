"""Cross-check independently metered weather windows, retaining rejected openings."""

import argparse
import json
from hashlib import file_digest
from math import hypot
from pathlib import Path


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def summarize(report_path, case_path):
    report = json.loads(report_path.read_bytes())
    prefix = report_path.with_suffix("")
    result = report_path.with_suffix(".result.json")
    if (digest(result) != report["result_sha256"] or digest(case_path) != report["case_sha256"]
            or report["required_minutes"] != 30 or report["request"]["sample_step_seconds"] != 1):
        raise ValueError(f"input or clock mismatch for {prefix}")
    case = json.loads(case_path.read_bytes())
    if (case["fleet_profile"]["start"] != report["window_start"]
            or case["network"]["regions"][0]["id"] != report["region"]):
        raise ValueError(f"window identity mismatch for {prefix}")
    row = dict(report=prefix.name, case=case_path.name, case_sha256=report["case_sha256"],
               report_sha256=digest(report_path), result_sha256=report["result_sha256"],
               source_sha256=report["source_sha256"], region=report["region"], start=report["window_start"],
               status=report["execution_status"], minutes=report["completed_minutes"], reason=report["reason"])
    if row["minutes"] != 30 or row["status"] != "passed":
        return row
    paths = {kind: Path(f"{prefix}-{kind}.json") for kind in ("newton", "audit", "ramps")}
    checks = {key: json.loads(path.read_bytes()) for key, path in paths.items()}
    if any(item["result_sha256"] != row["result_sha256"] for item in checks.values()):
        raise ValueError(f"audit binding mismatch for {prefix}")
    meter, ac = checks["audit"], checks["newton"]
    ramps = checks["ramps"]["resources"]
    expected = {device["id"] for kind in ("wind", "pv") for device in case["fleet_profile"][kind]}
    if (meter["source_sha256"] != row["source_sha256"] or ac["source_sha256"] != row["source_sha256"]
            or meter["bill"] != report["bill"] or meter["minutes"] != 30
            or not meter["certified_native_intervals"] == report["certified_native_intervals"] == ac["samples"] == 1800
            or ramps.keys() != expected or any(len(r["end_p_mw"]) != 30 for r in ramps.values())):
        raise ValueError(f"audit coverage mismatch for {prefix}")
    pf = meter["daily_power_factor"]
    lines = []
    for item in pf["rows"]:
        if not item["energized"]:
            continue
        if item["metered_minutes"] != 30:
            raise ValueError("incomplete energized line data")
        p = item["import_mwh"]
        q = item["reactive_import_mvarh"] + item["reactive_export_mvarh"]
        lines.append(dict(label=item["line"]["label"], export_mwh=item["export_mwh"],
                          window_pf=p / hypot(p, q) if p or q else None,
                          warning_minutes=item["warning_minutes"], daily_status=item["status"]))
    row.update(
        audits={key: digest(path) for key, path in paths.items()},
        certified_seconds=ac["samples"], purchased_mwh=meter["bill"]["full_period_purchased_mwh"],
        voltage_capacity=ac["continuous"], max_error=ac["max_absolute_error"],
        minimum_receiving_mw=min(meter["minimum_receiving_mw"].values()),
        pcc_warning_minutes=pf["pcc_warning_minutes"], lines=lines,
        max_ramp_excess=max(r["excess_mw_per_minute"] for r in ramps.values()),
        min_available_margin=min(r["minimum_availability_margin_mw"] for r in ramps.values()),
        intervention_minutes=(len(checks["ramps"]["interventions_by_minute"])
                              if "interventions_by_minute" in checks["ramps"] else None),
    )
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--case", nargs=2, type=Path, action="append", default=[], metavar=("REPORT", "INPUT"))
    args = parser.parse_args()
    overrides = dict(args.case)
    if (len(set(args.reports)) != len(args.reports) or len(overrides) != len(args.case)
            or not overrides.keys() <= set(args.reports)):
        parser.error("duplicate path or unrelated case override")
    rows = [summarize(p, overrides.get(p, p.with_suffix(".case.json"))) for p in args.reports]
    result = dict(scope="independent_half_hours_including_rejections_no_daily_pf_rating",
                  script_sha256=digest(Path(__file__)), windows=rows)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
