"""Compare 1, 0.5 and 0.25 s grids for saved raw single/cluster execution evidence."""

import argparse
import json
from pathlib import Path
from typing import TypedDict

from oilfield_energy.modules.resources.api import (
    refine_device_path,
    refine_available_path,
)
from oilfield_energy.modules.resources.contracts import MultiDevicePathTrace
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence
from oilfield_energy.workflows.single_execution.contracts import UnifiedExecution


class RefinementRow(TypedDict):
    minute: int
    region: str
    steps_seconds: list[float]
    samples: list[int]
    endpoint_energy_error_mwh: list[float]
    common_energy_error_mwh: float
    common_power_error_mw: float
    common_reactive_error_mvar: float
    recorded_endpoint_matches: bool


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("single", "cluster"), required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--energy-tolerance-mwh", type=float, default=1e-12)
    args = parser.parse_args()
    if not 0 < args.energy_tolerance_mwh < float("inf"):
        parser.error("energy tolerance must be finite and positive")
    import hashlib

    raw = args.input.read_bytes()
    results: list[RefinementRow] = []
    if args.kind == "single":
        evidence = UnifiedExecution.model_validate_json(raw)
        rows = (
            (
                row.step,
                "single",
                evidence.domain.devices,
                row.before,
                row.command,
                row.after,
                row.simulation.external if row.simulation else None,
            )
            for row in evidence.steps
        )
    else:
        evidence = ClusterSafetyEvidence.model_validate_json(raw)
        rows = (
            (
                row.minute,
                region.region,
                region.devices,
                before,
                command,
                after,
                row.simulation[i].external if row.simulation else None,
            )
            for row in evidence.steps
            for i, (region, before, command, after) in enumerate(
                zip(
                    evidence.domain.regions,
                    row.before,
                    row.commands,
                    row.after,
                    strict=True,
                )
            )
        )
    for minute, region, model, before, command, after, external in rows:
        report = (
            refine_device_path(model, before, command)
            if external is None
            else refine_available_path(
                model, before, command, tuple(s.available_mw for s in external.samples),
                forcing_step_seconds=external.policy.step_seconds,
            )
        )
        results.append(
            {
                "minute": minute,
                "region": region,
                "steps_seconds": [t.step_seconds for t in report.traces],
                "samples": [len(t.samples) for t in report.traces],
                "endpoint_energy_error_mwh": [
                    max(
                        (row.endpoint_energy_error_mwh for row in t.storage.values()),
                        default=0.0,
                    )
                    if isinstance(t, MultiDevicePathTrace)
                    else t.endpoint_energy_error_mwh
                    for t in report.traces
                ],
                "common_energy_error_mwh": report.maximum_common_energy_error_mwh,
                "common_power_error_mw": report.maximum_common_power_error_mw,
                "common_reactive_error_mvar": report.maximum_common_reactive_error_mvar,
                "recorded_endpoint_matches": all(
                    t.samples[-1].state == after for t in report.traces
                ),
            }
        )
    passed = bool(results) and all(
        row["recorded_endpoint_matches"]
        and row["common_energy_error_mwh"] <= args.energy_tolerance_mwh
        and max(row["endpoint_energy_error_mwh"]) <= args.energy_tolerance_mwh
        and row["common_power_error_mw"] == row["common_reactive_error_mvar"] == 0
        for row in results
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            {
                "version": "declared-path-refinement-v2",
                "input_sha256": hashlib.sha256(raw).hexdigest(),
                "scope": "declared piecewise-linear path integration with fixed forcing; not physical time-step convergence, model validation or AC convergence order",
                "energy_tolerance_mwh": args.energy_tolerance_mwh,
                "passed": passed,
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    if not passed:
        raise SystemExit("refinement did not pass; inspect the output report")


if __name__ == "__main__":
    main()
