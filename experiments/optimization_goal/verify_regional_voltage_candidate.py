"""Compare an installed single-grid backup and its voltage candidate on a captured window."""

import argparse
import json
from hashlib import file_digest, sha256
from importlib import import_module
from itertools import islice
from pathlib import Path
from typing import cast

from oilfield_energy.bootstrap.adapters.fleet_environment import observed_single_envelope
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.highs import solve_linear_dispatch
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceModel, MultiDeviceState
from oilfield_energy.modules.studies.contracts import ExternalCycle
from oilfield_energy.workflows.single_execution.api import (
    UnifiedSingleController,
    audit_finite_forecast,
    execution_bill,
    meter_external_minute,
    prefer_economic_finite_backup,
)
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain, UnifiedStep

from .audit_cluster_incomers import ArchiveStream


def _meter(domain: UnifiedDomain, rows: tuple[UnifiedStep, ...], cycles: tuple[ExternalCycle, ...]) -> dict:
    backup, rates = domain.finite_backup, domain.economic_rates
    assert backup is not None and rates is not None
    charges = []
    minima = dict.fromkeys(backup.required_receiving_branches, float("inf"))
    voltage_min, voltage_max = float("inf"), 0.0
    for minute, (step, cycle) in enumerate(zip(rows, cycles, strict=True)):
        trace = step.simulation
        receiving = (trace.feeder_receiving_lower_mw or {}) if trace else {}
        if (
            trace is None or trace.failure or len(trace.interval_certified) != 60
            or not all(trace.interval_certified) or step.external_continuation != "certified"
            or len(trace.interval_network) != 60 or any(not row.voltage_bounds_pu for row in trace.interval_network)
            or not minima.keys() <= receiving.keys() or any(receiving[i] < 0 for i in minima)
        ):
            raise ValueError(f"native continuation unproven at window minute {minute}: {step.external_failure}")
        charges.append(meter_external_minute(
            domain.network, domain.devices, cycle, trace.device,
            domain.economic_prices_cny_per_mwh[minute], rates.storage_throughput_cny_per_mwh,
        ))
        for index in minima:
            minima[index] = min(minima[index], receiving[index])
        for interval in trace.interval_network:
            voltage_min = min(voltage_min, *(bound.low for bound in interval.voltage_bounds_pu))
            voltage_max = max(voltage_max, *(bound.high for bound in interval.voltage_bounds_pu))
    bill = execution_bill(len(cycles), len(charges), charges)
    return {
        "certified_native_intervals": 60 * len(charges),
        "minimum_receiving_mw": minima,
        "voltage_envelope_pu": [voltage_min, voltage_max],
        "bill": bill.model_dump(mode="json"),
    }


def _replay(domain: UnifiedDomain, state: MultiDeviceState, cycles: tuple[ExternalCycle, ...]) -> dict:
    controller = UnifiedSingleController(domain, state)
    rows = tuple(controller.advance(
        observed_single_envelope(domain, cycle.samples[0]), context_id=domain.context_id,
        target=(0, 0), proposal=None, external=cycle, sample_step_seconds=1,
    ) for cycle in cycles)
    return _meter(domain, rows, cycles)


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("result", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--start", type=int, required=True)
    cli.add_argument("--minutes", type=int, default=8)
    args = cli.parse_args()
    start, stop = args.start, args.start + args.minutes
    source = source_digest()
    parser = cast(ArchiveStream, import_module("ijson"))
    root = "single_execution.unified"
    with args.result.open("rb") as stream:
        domain = UnifiedDomain.model_validate(next(parser.items(stream, root + ".domain", use_float=True)))
    backup = domain.finite_backup
    if (
        backup is None or backup.checkpoints or not backup.required_receiving_branches
        or not 0 <= start < stop <= len(backup.commands) or domain.energy_tasks
        or not isinstance(domain.devices, MultiDeviceModel) or domain.devices.storages
    ):
        cli.error("the window must cover a finite renewable-only study with scoped receiving")
    with args.result.open("rb") as stream:
        window = tuple(
            UnifiedStep.model_validate(row)
            for row in islice(parser.items(stream, root + ".steps.item", use_float=True), start, stop)
        )
    if tuple(row.step for row in window) != tuple(range(start, stop)) or not isinstance(window[0].before, MultiDeviceState):
        raise ValueError("recorded window lacks contiguous per-device states")
    prepared_cycles = []
    for row in window:
        cycle = row.simulation.external if row.simulation is not None else None
        if cycle is None or cycle.start_second != row.step * 60 or cycle.policy.step_seconds != 1:
            raise ValueError(f"missing native input at minute {row.step}")
        prepared_cycles.append(cycle.model_copy(update={"start_second": (row.step - start) * 60}))
    reference = UnifiedDomain.model_validate(domain.model_copy(update={
        "forecasts": domain.forecasts[start:stop],
        "load_changes": domain.load_changes[start:stop],
        "opening_renewable_availability": domain.opening_renewable_availability if start == 0 else {},
        "economic_prices_cny_per_mwh": domain.economic_prices_cny_per_mwh[start:stop],
        "finite_backup": backup.model_copy(update={"commands": backup.commands[start:stop], "purchase_comparison": None}),
    }).model_dump())
    initial = window[0].before
    candidate = prefer_economic_finite_backup(reference, initial, solve_linear_dispatch)
    selected = candidate.finite_backup
    assert selected is not None and candidate.network == reference.network
    forecast = audit_finite_forecast(candidate, point_box(initial), selected.required_receiving_branches)
    cycles = tuple(prepared_cycles)
    summaries = {
        "archived_feedback": _meter(reference, window, cycles),
        "reference": _replay(reference, initial, cycles),
        "selected": _replay(candidate, initial, cycles),
    }
    with args.result.open("rb") as raw:
        input_hash = file_digest(raw, "sha256").hexdigest()
    if source_digest() != source:
        raise ValueError("source changed during the window comparison")
    report = {
        "scope": "paired_regional_native_window_from_the_same_observed_initial_state",
        "source_sha256": source, "input_sha256": input_hash,
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "window_minutes": [start, stop], "receiving_branch_indices": selected.required_receiving_branches,
        "selected_forecast_purchase_mwh": forecast.purchase_mwh.model_dump(),
        "purchase_comparison": selected.purchase_comparison.model_dump() if selected.purchase_comparison else None,
        **summaries,
    }
    with args.output.open("x", encoding="utf8") as target:
        json.dump(report, target, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
