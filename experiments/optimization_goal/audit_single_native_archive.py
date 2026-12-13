"""Verify the clock, state chain and root receiving bounds of a native archive."""

import argparse
import json
from fractions import Fraction
from gzip import open as gzip_open
from hashlib import file_digest, sha256
from pathlib import Path
from typing import TYPE_CHECKING

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import DeviceState, MultiDeviceState
from oilfield_energy.workflows.single_execution.api import execution_bill, meter_external_minute
from oilfield_energy.workflows.single_execution.contracts import ExecutionCharges, UnifiedDomain

from .replay_single_linear import downstream_buses, minimum_net_demand
from .single_native_replay import SingleNativeMinute

if TYPE_CHECKING:
    from .native_meter_inputs import NativeMeterInputs


def audit_native_archive(
    archive: Path,
    domain: UnifiedDomain,
    initial: DeviceState,
    prefix_minutes: int | None,
    *,
    meter: bool = False,
    inputs: "NativeMeterInputs | None" = None,
) -> dict[str, object]:
    """Check recorded AC coverage and recompute receiving bounds from the stored paths."""
    backup = domain.finite_backup
    if backup is None:
        raise ValueError("the original finite backup is required")
    minutes = len(backup.commands) if prefix_minutes is None else prefix_minutes
    if not 1 <= minutes <= len(backup.commands):
        raise ValueError("the requested evidence must lie within the finite backup clock")
    rates = domain.economic_rates
    prices = domain.economic_prices_cny_per_mwh
    if inputs is not None and not meter:
        raise ValueError("matched inputs require metering")
    if meter and (rates is None or len(prices) < minutes):
        raise ValueError("native metering needs the original rates and minute prices")
    network = domain.network
    subtrees = downstream_buses(network)
    root_subtrees = {
        i: subtrees[i]
        for i, branch in enumerate(network.branches)
        if branch.parent == network.slack
    }
    positions = tuple(network.buses.index(device.bus) for device in domain.devices.resources)
    device_axes = {
        i: tuple(j for j, bus in enumerate(positions) if bus in buses)
        for i, buses in root_subtrees.items()
    }
    resource_ids = tuple(device.resource_id for device in domain.devices.resources)
    digest = sha256()
    minima: dict[int, Fraction] = {}
    unproven = dict.fromkeys(root_subtrees, 0)
    receiving_scope = set(backup.required_receiving_branches)
    certified_feeder_minima: dict[int, float] = {}
    certified_feeder_minutes: dict[int, int] = {}
    completed_energy_tasks: dict[str, float] = {}
    excursions = 0
    packets = 0
    adopted_revisions = 0
    retained_revisions = 0
    charges: list[ExecutionCharges] = []
    plan_starts: list[int] = []
    current = initial
    with gzip_open(archive, "rb") as stream:
        for minute in range(minutes):
            raw = stream.readline()
            if not raw.endswith(b"\n"):
                raise ValueError(f"native minute {minute} is missing or incomplete")
            digest.update(raw)
            record = SingleNativeMinute.model_validate_json(raw)
            step = record.step
            plan_starts.extend(plan.start_step for plan in record.plans)
            trace = step.simulation
            if (
                step.step != minute
                or step.before != current
                or step.plan_index >= len(plan_starts)
                or plan_starts[step.plan_index] + step.plan_offset != minute
                or trace is None
                or trace.context_id != domain.context_id
                or trace.start_seconds != minute * 60
                or trace.external is None
                or trace.external.bus_ids != network.buses
                or trace.external.resource_ids != resource_ids
                or step.external_continuation != "certified"
                or len(trace.interval_certified) != 60
                or not all(trace.interval_certified)
                or trace.device.samples[0].state != step.before
                or trace.device.samples[-1].state != step.after
            ):
                raise ValueError(
                    f"native minute {minute} does not match the certified clock and state"
                )
            backup.check_energy(minute + 1, point_box(step.after))
            for task in domain.energy_tasks:
                if task.deadline_step == minute + 1:
                    energy = task.measured_energy(step.after)
                    if not task.energy_mwh.contains(energy):
                        raise ValueError(f"native minute {minute} misses energy task {task.task_id}")
                    completed_energy_tasks[task.task_id] = energy
            receiving = trace.feeder_receiving_lower_mw or {}
            if not receiving_scope <= receiving.keys() or any(
                receiving[i] < 0 for i in receiving_scope
            ):
                raise ValueError(f"native minute {minute} lacks scoped continuous receiving evidence")
            for branch, lower in receiving.items():
                if not 0 <= branch < len(network.branches) or lower < 0:
                    raise ValueError(f"native minute {minute} has invalid continuous receiving evidence")
                certified_feeder_minima[branch] = min(certified_feeder_minima.get(branch, lower), lower)
                certified_feeder_minutes[branch] = certified_feeder_minutes.get(branch, 0) + 1
            current = step.after
            excursions += int(step.first_forecast_excursion is not None)
            packets += int(step.renewable_packet_admission is not None)
            adopted_revisions += sum(row.status == "adopted" for row in step.renewable_revisions)
            retained_revisions += sum(row.status == "retained" for row in step.renewable_revisions)
            if meter:
                assert rates is not None
                if inputs is not None:
                    inputs.verify(minute, trace.external)
                charges.append(
                    meter_external_minute(
                        network, domain.devices, trace.external, trace.device,
                        prices[minute], rates.storage_throughput_cny_per_mwh,
                        line_meter=inputs.meter if inputs is not None else None,
                    )
                )
            for branch, buses in root_subtrees.items():
                bound = minimum_net_demand(trace, buses, device_axes[branch])
                minima[branch] = min(minima.get(branch, bound), bound)
                unproven[branch] += int(bound < 0)
        if prefix_minutes is None and stream.read(1):
            raise ValueError("archive extends beyond the finite backup clock")

    return {
        "scope": "recorded_native_ac_archive"
        if prefix_minutes is None
        else "recorded_native_prefix",
        "archive_decoded_sha256": digest.hexdigest(),
        "minutes": minutes,
        "recorded_certified_intervals": minutes * 60,
        "retained_plan_count": len(plan_starts),
        "recorded_forecast_excursions": excursions,
        "adopted_renewable_packets": packets,
        "adopted_renewable_revisions": adopted_revisions,
        "retained_renewable_revisions": retained_revisions,
        "native_ac_receiving_minima_mw": certified_feeder_minima,
        "native_ac_receiving_covered_minutes": certified_feeder_minutes,
        "required_receiving_branches": sorted(receiving_scope),
        "completed_energy_tasks_mwh": completed_energy_tasks,
        "root_receiving": {
            i: {
                "receiving_bus": network.buses[network.branches[i].child],
                "minimum_lower_mw": str(minimum),
                "unproven_minutes": unproven[i],
            }
            for i, minimum in minima.items()
        },
        "last_state": current.model_dump(mode="json"),
        **(inputs.result() if inputs is not None else {}),
        **(
            {"point_bill": execution_bill(len(backup.commands), minutes, charges).model_dump(mode="json")}
            if meter else {}
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prefix-minutes", type=int)
    parser.add_argument("--meter", action="store_true", help="independently meter the archived physical samples")
    parser.add_argument("--matched-case", type=Path, help="verify the full external series and line meters")
    parser.add_argument("--exchange-seconds", type=int, nargs="+", default=[])
    args = parser.parse_args()
    if args.exchange_seconds and not args.matched_case:
        parser.error("exchange windows require a matched case")
    code_sha256 = source_digest()
    experiment_sha256 = sha256(Path(__file__).read_bytes()).hexdigest()
    try:
        raw = args.plan.read_bytes()
        frozen = json.loads(raw)
        domain = UnifiedDomain.model_validate(frozen["domain"])
        inputs = None
        if args.matched_case:
            from .native_meter_inputs import NativeMeterInputs

            if domain.finite_backup is None:
                raise ValueError("missing finite strategy")
            inputs = NativeMeterInputs(
                args.matched_case, frozen["frozen_revision"], domain,
                args.prefix_minutes if args.prefix_minutes is not None else len(domain.finite_backup.commands),
                tuple(args.exchange_seconds),
            )
        result = audit_native_archive(
            args.archive,
            domain,
            MultiDeviceState.model_validate(frozen["initial"]),
            args.prefix_minutes,
            meter=args.meter or inputs is not None,
            inputs=inputs,
        )
    except (ValueError, EOFError, OSError) as error:
        parser.exit(status=1, message=f"Native archive audit failed: {error}\n")
    result["plan_sha256"] = sha256(raw).hexdigest()
    if args.prefix_minutes is None:
        with args.archive.open("rb") as stream:
            result["archive_sha256"] = file_digest(stream, "sha256").hexdigest()
    if args.matched_case:
        result["meter_inputs_sha256"] = sha256(Path(__file__).with_name("native_meter_inputs.py").read_bytes()).hexdigest()
    result["code_sha256"] = code_sha256
    result["experiment_sha256"] = experiment_sha256
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
