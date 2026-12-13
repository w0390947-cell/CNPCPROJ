"""Stream a standard single-grid result and independently meter its native samples."""

import argparse
import json
from hashlib import file_digest, sha256
from importlib import import_module, metadata
from pathlib import Path
from typing import cast

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower as round_down
from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    DailyPowerFactorAssessment,
)
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceState
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile
from oilfield_energy.workflows.single_execution.api import (
    execution_bill,
    meter_external_minute,
)
from oilfield_energy.workflows.single_execution.contracts import (
    ExecutionBill,
    UnifiedDomain,
    UnifiedStep,
)

from .audit_cluster_incomers import ArchiveStream
from .replay_single_linear import downstream_buses, minimum_net_demand


def audit(path: Path, *, derive_root_demand: bool = False) -> dict[str, object]:
    parser = cast(ArchiveStream, import_module("ijson"))

    def read(key: str) -> object:
        with path.open("rb") as stream:
            return next(parser.items(stream, key, use_float=True))

    root = "single_execution.unified"
    expected = ExecutionBill.model_validate(read("execution_bill"))
    expected_pf = DailyPowerFactorAssessment.model_validate(read("daily_power_factor"))
    domain = UnifiedDomain.model_validate(read(f"{root}.domain"))
    initial = MultiDeviceState.model_validate(read(f"{root}.initial"))
    snapshot = read("single_execution.input_record.input_snapshot_json")
    if not isinstance(snapshot, str):
        raise ValueError("the native result lacks its frozen input snapshot")
    study = SingleFleetProfile.model_validate(json.loads(snapshot)["study"])
    minutes = study.periods * study.step_minutes
    if (expected.requested_minutes, expected.completed_minutes, expected.metered_minutes) != (minutes,) * 3:
        raise ValueError("the archived bill does not cover the declared request")

    backup = domain.finite_backup
    rates = domain.economic_rates
    if (backup is None and not derive_root_demand) or (backup and len(backup.commands) != minutes) or rates is None:
        raise ValueError("a certified finite strategy and its original metering rates are required")
    identifiers = cast(list[dict[str, str]], read("single_execution.initial_network.branches"))
    branch_ids = tuple(item["id"] for item in identifiers)
    meter = DailyLineMeter(study.daily_power_factor_lines, domain.network, branch_ids, study.start, minutes)
    required = set(backup.required_receiving_branches) if backup else set()
    required.update(getattr(domain, "receiving_branches", ()))
    subtrees = downstream_buses(domain.network) if derive_root_demand else {}
    roots = {
        i: (subtrees[i], tuple(
            j for j, device in enumerate(domain.devices.resources)
            if domain.network.buses.index(device.bus) in subtrees[i]
        ))
        for i, branch in enumerate(domain.network.branches)
        if derive_root_demand and branch.parent == domain.network.slack
    }
    if not (required or roots) or any(not 0 <= i < len(branch_ids) for i in required):
        raise ValueError("the finite strategy lacks a valid receiving scope")
    minima = dict.fromkeys(required, float("inf"))
    demand_minima = dict.fromkeys(roots, float("inf"))
    with path.open("rb") as stream:
        starts = tuple(parser.items(stream, f"{root}.plans.item.start_step", use_float=True))

    charges = []
    completed_tasks = {}
    current = initial
    with path.open("rb") as stream:
        for minute, raw in enumerate(parser.items(stream, f"{root}.steps.item", use_float=True)):
            step = UnifiedStep.model_validate(raw)
            trace = step.simulation
            if (
                minute >= minutes or step.step != minute or step.before != current
                or step.plan_index >= len(starts) or starts[step.plan_index] != minute - step.plan_offset
                or trace is None or trace.external is None or trace.context_id != domain.context_id
                or trace.start_seconds != minute * 60 or trace.external.start_second != minute * 60
                or step.external_continuation != "certified" or trace.failure
                or len(trace.interval_certified) != 60 or not all(trace.interval_certified)
                or trace.device.samples[0].state != step.before or trace.device.samples[-1].state != step.after
            ):
                raise ValueError(f"incomplete native state, clock or proof at minute {minute}")
            receiving = trace.feeder_receiving_lower_mw or {}
            if not required <= receiving.keys() or any(receiving[i] < 0 for i in required):
                raise ValueError(f"missing required continuous receiving proof at minute {minute}")
            for index in required:
                minima[index] = min(minima[index], receiving[index])
            for index, (buses, devices) in roots.items():
                bound = minimum_net_demand(trace, buses, devices)
                if bound < 0:
                    raise ValueError(f"root net demand not proven at minute {minute}, branch {index}")
                demand_minima[index] = min(demand_minima[index], round_down(bound))
            current = step.after
            if backup is not None:
                backup.check_energy(minute + 1, point_box(current))
            for task in domain.energy_tasks:
                if task.deadline_step == minute + 1:
                    energy = task.measured_energy(current)
                    if not task.energy_mwh.contains(energy):
                        raise ValueError(f"missed energy task {task.task_id} at minute {minute}")
                    completed_tasks[task.task_id] = energy
            charges.append(meter_external_minute(
                domain.network, domain.devices, trace.external, trace.device,
                study.purchase_price[minute // study.step_minutes], rates.storage_throughput_cny_per_mwh,
                line_meter=meter,
            ))
            if (minute + 1) % 240 == 0:
                print(f"Independently metered {minute + 1}/{minutes} minutes", flush=True)

    recomputed = execution_bill(minutes, len(charges), charges, comparison_inputs=expected.comparison_input_sha256)
    recomputed_pf = meter.result()
    if recomputed != expected or recomputed_pf != expected_pf:
        raise ValueError("recomputed bill or daily line assessment differs from the archive")
    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    return {
        "scope": "standard_native_state_chain_receiving_evidence_and_independent_point_metering",
        "result_sha256": digest, "parser_version": metadata.version("ijson"),
        "minutes": minutes, "certified_native_intervals": minutes * 60,
        "minimum_receiving_mw": {branch_ids[index]: bound for index, bound in sorted(minima.items())},
        **({"minimum_root_net_demand_mw": {branch_ids[i]: v for i, v in demand_minima.items()}} if roots else {}),
        "completed_energy_tasks_mwh": completed_tasks, "bill": recomputed.model_dump(mode="json"),
        "daily_power_factor": recomputed_pf.model_dump(mode="json"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--derive-root-demand", action="store_true")
    args = parser.parse_args()
    result = audit(args.result, derive_root_demand=args.derive_root_demand)
    result.update(source_sha256=source_digest(), experiment_sha256=sha256(Path(__file__).read_bytes()).hexdigest())
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
