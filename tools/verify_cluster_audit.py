"""Reproduce item04 findings with the installed package and synthetic inputs.

Observers call the original implementations unchanged. No production files or
input data are modified. Each invocation requires a new evidence directory.
"""

import argparse
import hashlib
import json
from dataclasses import asdict, is_dataclass, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np

from oilfield_energy import service
from oilfield_energy.bootstrap.adapters.cluster_study import run_cluster_study
from oilfield_energy.bootstrap.adapters.project_dataset import build_synthetic_case


def encode(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise TypeError(type(value).__name__)


def save(output: Path, name: str, value: Any) -> None:
    (output / name).write_text(
        json.dumps(value, default=encode, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )


def hierarchy(output: Path, steps: int, cap: float | None) -> dict[str, Any]:
    """Historical mode name; all current execution evidence comes from the rolling service."""
    case = None if cap is None else replace(build_synthetic_case(steps=steps), cluster_import_limit_mw=cap)
    result = run_cluster_study(
        service.SimulationRequest(scenario_type=service.ScenarioType.CLUSTER_COORDINATION, steps=steps),
        output / "cluster_run", input_case=case,
    )
    execution = result.cluster_execution
    assert execution is not None
    return {
        "steps": steps,
        "algorithm_version": execution.algorithm_version,
        "execution_status": execution.status,
        "overall_passed": result.executive_summary.overall_passed,
        "stages": [stage.model_dump(mode="json") for stage in execution.stages],
        "rolling_updates": len(execution.rolling_updates),
    }


def storage_disabled(output: Path, steps: int) -> dict[str, Any]:
    observed: list[Any] = []
    original = service.run_admm_coordination

    def observe(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        observed.append(result)
        return result

    with patch.object(service, "run_admm_coordination", side_effect=observe):
        result = service.run_simulation(
            service.SimulationRequest(
                scenario_type=service.ScenarioType.CLUSTER_COORDINATION,
                storage_enabled=False,
                steps=steps,
                admm_max_iterations=220,
            )
        )
    save(output, "service_result.json", result.model_dump(mode="json"))
    save(output, "admm.json", observed[0])
    return {
        "storage_enabled": result.request.storage_enabled,
        "overall_passed": result.executive_summary.overall_passed,
        "headline": result.executive_summary.headline,
        "admm_storage": {
            name: {
                "maximum_charge_mw": float(np.max(schedule.storage_charge_mw)),
                "maximum_discharge_mw": float(np.max(schedule.storage_discharge_mw)),
                "throughput_mwh": float(
                    np.sum(schedule.storage_charge_mw + schedule.storage_discharge_mw)
                    * result.metadata.dt_hours
                ),
            }
            for name, schedule in observed[0].schedules.items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("hierarchy", "storage"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=8)
    parser.add_argument("--cap", type=float)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    root = Path(__file__).resolve().parents[1]
    save(
        args.output,
        "source_manifest.json",
        {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted((root / "src/oilfield_energy").rglob("*.py"))
        },
    )
    if args.mode == "hierarchy":
        summary = hierarchy(args.output, args.steps, args.cap)
    else:
        summary = storage_disabled(args.output, args.steps)
    save(args.output, "summary.json", summary)
    print(json.dumps(summary, default=encode, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
