"""Run one immutable source against a list of weather windows and audit each result."""

import argparse
import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest

from .audit_seasonal_windows import summarize


def run(module, *args, allow_rejection=False):
    status = subprocess.run(
        [sys.executable, "-m", f"experiments.optimization_goal.{module}", *map(str, args)],
        check=False,
    ).returncode
    if status != 0 and not (allow_rejection and status == 1):
        raise RuntimeError(f"{module} exited with status {status}")
    return status


def verify(source, output, version):
    path = output / source.name.removesuffix(".case.json")
    report = path.with_suffix(".json")
    if not report.exists():
        code = run("verify_regional_purchase", source, report, allow_rejection=True)
        if not report.exists():
            raise RuntimeError("execution failed before writing a report")
        if (code == 0) != (json.loads(report.read_bytes())["execution_status"] == "passed"):
            raise ValueError("exit status and archived execution disagree")
    info = json.loads(report.read_bytes())
    if (info["case_sha256"] != sha256(source.read_bytes()).hexdigest()
            or info["source_sha256"] != version or source_digest() != version):
        raise ValueError("unexpected execution source or input")
    if info["execution_status"] == "passed":
        result = path.with_suffix(".result.json")
        for module, tag, entry, flags in (
            ("measure_renewable_ramps", "ramps", report, ()),
            ("audit_regional_purchase_day", "audit", result, ("--derive-root-demand",)),
            ("audit_single_newton", "newton", result, ()),
        ):
            name = Path(f"{path}-{tag}.json")
            if not name.exists():
                run(module, entry, name, *flags)
    return summarize(report, source)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("inputs", type=Path, nargs="+")
    args = parser.parse_args()
    if (len({case.name for case in args.inputs}) != len(args.inputs)
            or any(not case.name.endswith(".case.json") for case in args.inputs)):
        parser.error("use distinct input basenames ending in .case.json")
    args.output.mkdir(exist_ok=True, parents=True)
    summary = args.output / "summary.json"
    if summary.exists():
        raise FileExistsError(summary)
    version = source_digest()
    records = []
    for source in args.inputs:
        print(f"Starting {source.name}", flush=True)
        row = verify(source, args.output, version)
        print(f"{row['report']}: {row['minutes']} minutes, {row['status']}", flush=True)
        records.append(row)
    if version != source_digest():
        raise ValueError("source changed during execution")
    with summary.open("x", encoding="utf8") as stream:
        json.dump(dict(scope="single_source_seasonal_windows_including_rejections",
                       source_sha256=version, script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                       windows=records), stream, ensure_ascii=False, indent=2, allow_nan=False)
