"""Replay a completed regional window with SVG-only controls and terminal recovery."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.workflows.single_execution.contracts import UnifiedExecution

from .feeder_svg_replay import replay


def run(report, output, reset_minutes):
    raw = report.with_suffix(".result.json").read_bytes()
    manifest = json.loads(report.read_bytes())
    prefix = report.with_suffix("")
    digest = sha256(raw).hexdigest()
    audits = {}
    for kind in ("audit", "newton", "ramps"):
        evidence = Path(f"{prefix}-{kind}.json").read_bytes()
        if json.loads(evidence)["result_sha256"] != digest:
            raise ValueError("audit refers to a different trajectory")
        audits[kind] = sha256(evidence).hexdigest()
    execution = UnifiedExecution.model_validate(json.loads(raw)["single_execution"]["unified"])
    if (manifest["result_sha256"] != digest or manifest["execution_status"] != "passed"
            or manifest["required_minutes"] != len(execution.steps)
            or execution.steps[0].before != execution.initial
            or any(a.after != b.before for a, b in zip(execution.steps, execution.steps[1:]))):
        raise ValueError("invalid window or incomplete handoff")
    trial = replay(execution.domain, execution.steps, 0, reset_minutes=reset_minutes)
    if abs(trial["reference"]["pcc"]["import_mwh"] - manifest["bill"]["full_period_purchased_mwh"]) > 1e-9:
        raise ValueError("reference meter mismatch")
    with output.open("x", encoding="utf8") as stream:
        json.dump(dict(scope="offline_reactive_only_fixed_active_paths_and_exact_terminal_state",
                       result_sha256=digest, audits=audits, source_sha256=source_digest(),
                       report_sha256=sha256(report.read_bytes()).hexdigest(),
                       dependencies={key: sha256(Path(__file__).with_name(key+".py").read_bytes()).hexdigest()
                                     for key in ("regional_svg_probe", "feeder_svg_replay",
                                                 "continuous_supply", "audit_cluster_native_pcc")},
                       trial=trial), stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reset-minutes", type=int)
    args = parser.parse_args()
    run(args.report, args.output, args.reset_minutes)
