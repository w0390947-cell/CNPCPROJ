"""Reproduce a linear finite backup against archived second-by-second observations."""

import argparse
import json
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower
from oilfield_energy.modules.dispatch.contracts import LinearDispatchInput
from oilfield_energy.modules.dispatch.highs import solve_linear_dispatch
from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    ExecutionNetworkMonitor,
)
from oilfield_energy.modules.power_flow.api import downstream_buses as downstream_buses
from oilfield_energy.modules.power_flow.contracts import (
    DailyPowerFactorAssessment,
)
from oilfield_energy.modules.resources.contracts import MultiDeviceState, TubeCommand
from oilfield_energy.modules.studies.contracts import ExecutionTrace
from oilfield_energy.workflows.single_execution.api import (
    UnifiedSingleController,
    build_linear_finite_backup,
    load_switch_incomer_floors as load_switch_incomer_floors,
    optimized_execution_bill,
)
from oilfield_energy.workflows.single_execution.contracts import (
    SingleExecution,
)


def load_result(
    path: Path,
) -> tuple[str, SingleExecution, DailyPowerFactorAssessment | None]:
    raw = path.read_bytes()
    result = json.loads(raw)
    lines = result.get("daily_power_factor")
    return (
        sha256(raw).hexdigest(),
        SingleExecution.model_validate(result["single_execution"]),
        DailyPowerFactorAssessment.model_validate(lines) if lines is not None else None,
    )


def minimum_net_demand(
    trace: ExecutionTrace,
    buses: tuple[int, ...],
    devices: tuple[int, ...],
) -> Fraction:
    """Lower-bound receiving P using downstream net demand and nonnegative active losses."""
    external = trace.external
    if external is None or trace.disturbance != "native_second_linear":
        raise ValueError("incomer proof requires native linear samples")

    def net_demand(loads: tuple[float, ...], injection: tuple[float, ...]) -> Fraction:
        return sum((Fraction(loads[i]) for i in buses), Fraction(0)) - sum(
            (Fraction(injection[i]) for i in devices), Fraction(0)
        )

    # Over each linear second the sum reaches its minimum at an endpoint.
    # Include both sides of any declared load jump at the minute boundary.
    minimum = min(
        net_demand(load.load_p_mw, device.state.p_mw)
        for load, device in zip(external.samples, trace.device.samples, strict=True)
    )
    if external.closing_load is not None:
        minimum = min(
            minimum,
            net_demand(
                external.closing_load.load_p_mw, trace.device.samples[-1].state.p_mw
            ),
        )
    return minimum


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "opening_result", type=Path, help="archived run with no certified backup"
    )
    parser.add_argument(
        "observed_result", type=Path, help="matched run with complete external samples"
    )
    parser.add_argument("output", type=Path)
    parser.add_argument("--minimum-incomer-import-mw", type=float)
    parser.add_argument("--minimum-incomer-power-factor", type=float)
    parser.add_argument("--check-finite-load-switch", action="store_true")
    parser.add_argument("--reserve-incomer-load-switch", action="store_true")
    args = parser.parse_args()
    if args.minimum_incomer_power_factor is not None and (
        args.minimum_incomer_import_mw is None
        or not 0 < args.minimum_incomer_power_factor <= 1
    ):
        parser.error(
            "incomer power factor requires a receiving floor and a ratio in (0, 1]"
        )
    if args.reserve_incomer_load_switch and (
        not args.check_finite_load_switch or args.minimum_incomer_import_mw is None
    ):
        parser.error(
            "incomer load-switch reserve requires the split held-load check and line floors"
        )
    code_hash = source_digest()
    experiment_hash = sha256(Path(__file__).read_bytes()).hexdigest()
    opening_hash, opening, _ = load_result(args.opening_result)
    observed_hash, observed, observed_lines = load_result(args.observed_result)
    start = opening.unified
    evidence = observed.unified
    if (
        start is None
        or evidence is None
        or start.initial != evidence.initial
        or start.domain.finite_backup is not None
        or evidence.domain.finite_backup is None
        or not isinstance(start.initial, MultiDeviceState)
        or len(evidence.steps) != len(start.domain.forecasts)
    ):
        raise ValueError(
            "archives must share the opening state and cover the requested horizon"
        )

    if observed.initial_network is None:
        raise ValueError("archive is missing the branch metering axis")
    branch_ids = tuple(branch.id for branch in observed.initial_network.branches)
    lines = (
        tuple(dict.fromkeys(row.line for row in observed_lines.rows))
        if observed_lines
        else ()
    )
    network = start.domain.network
    floors = ()
    if args.minimum_incomer_import_mw is not None:
        if args.minimum_incomer_import_mw < 0:
            raise ValueError("minimum incomer import must be nonnegative")
        roots = tuple(
            i
            for i, branch in enumerate(network.branches)
            if branch.parent == network.slack
        )
        meters = {(line.flow_branch_id, line.station_bus) for line in lines}
        if not roots or any(
            (branch_ids[i], network.buses[network.branches[i].child]) not in meters
            for i in roots
        ):
            raise ValueError(
                "root incomers need receiving-end metering before imposing candidate limits"
            )
        floors = tuple((i, args.minimum_incomer_import_mw) for i in roots)

    domain = start.domain
    if args.check_finite_load_switch:
        research = type(domain.research).model_validate(
            {**domain.research.model_dump(), "check_finite_load_switch": True}
        )
        domain = domain.model_copy(update={"research": research})
    reserve_floors = (
        load_switch_incomer_floors(domain, floors)
        if args.reserve_incomer_load_switch
        else {}
    )

    def solve(inputs: LinearDispatchInput) -> TubeCommand:
        power_factors = (
            tuple((i, args.minimum_incomer_power_factor) for i, _ in floors)
            if args.minimum_incomer_power_factor is not None
            else ()
        )
        return solve_linear_dispatch(
            replace(
                inputs,
                candidate_receiving_floors=reserve_floors.get(
                    inputs.forecast_step, floors
                ),
                candidate_receiving_power_factors=power_factors,
            )
        )

    prepared = build_linear_finite_backup(
        domain,
        start.initial,
        evidence.domain.finite_backup.checkpoints,
        solve,
    )
    controller = UnifiedSingleController(prepared, start.initial)
    subtree = downstream_buses(prepared.network)
    device_buses = tuple(
        prepared.network.buses.index(r.bus) for r in prepared.devices.resources
    )
    receiving_devices = {
        i: tuple(j for j, bus in enumerate(device_buses) if bus in subtree[i])
        for i, _ in floors
    }
    receiving_bounds: dict[str, Fraction] = {}
    certified_seconds = 0
    for row in evidence.steps:
        if row.simulation is None or row.simulation.external is None:
            raise ValueError(
                f"missing archived external samples at minute {row.step + 1}"
            )
        step = controller.advance(
            row.observed,
            context_id=prepared.context_id,
            target=(0.0, 0.0),
            proposal=None,
            external=row.simulation.external,
            sample_step_seconds=1,
        )
        simulation = step.simulation
        if (
            simulation is None
            or len(simulation.interval_certified) != 60
            or not all(simulation.interval_certified)
            or step.external_continuation != "certified"
        ):
            raise ValueError(
                f"minute {step.step + 1} failed closed-loop proof: {step.external_failure}"
            )
        certified_seconds += len(simulation.interval_certified)
        for i, devices in receiving_devices.items():
            bound = minimum_net_demand(simulation, subtree[i], devices)
            key = branch_ids[i]
            receiving_bounds[key] = min(receiving_bounds.get(key, bound), bound)

    if prepared.economic_rates is None or not isinstance(
        controller.state, MultiDeviceState
    ):
        raise ValueError("archive is missing economic rates or identified storage")
    run = observed.model_copy(
        update={
            "unified": evidence.model_copy(
                update={
                    "domain": prepared,
                    "steps": tuple(controller.steps),
                }
            )
        }
    )
    meter = (
        DailyLineMeter(
            lines,
            prepared.network,
            branch_ids,
            observed.initial_network.start,
            len(evidence.steps),
        )
        if lines
        else None
    )
    monitor = ExecutionNetworkMonitor(
        prepared.network,
        branch_ids,
        sample_seconds=1,
        power_factor_warning=observed_lines.threshold
        if observed_lines
        else prepared.network.pf_min,
    )
    bill = optimized_execution_bill(
        run,
        prepared.economic_prices_cny_per_mwh,
        1,
        prepared.economic_rates.storage_throughput_cny_per_mwh,
        line_meter=meter,
        network_monitor=monitor,
    )
    payload = {
        "input_sha256": opening_hash,
        "native_sample_archive_sha256": observed_hash,
        "code_sha256": code_hash,
        "experiment_sha256": experiment_hash,
        "runtime": research_runtime(),
        "domain": prepared.model_dump(mode="json"),
        "execution_bill": bill.model_dump(mode="json"),
        "actual_network": monitor.result(
            len(evidence.steps),
            len(controller.steps),
            None,
            certification_performed=True,
        ).model_dump(mode="json"),
        "daily_power_factor": meter.result().model_dump(mode="json") if meter else None,
        "candidate_minimum_incomer_import_mw": {
            branch_ids[i]: floor for i, floor in floors
        },
        "incomer_load_switch_floors_mw": {
            str(step + 1): {branch_ids[i]: floor for i, floor in margins}
            for step, margins in reserve_floors.items()
        },
        "candidate_minimum_incomer_power_factor": args.minimum_incomer_power_factor,
        "receiving_net_demand_lower_mw": {
            key: lower(bound) for key, bound in receiving_bounds.items()
        },
        "terminal_mwh": controller.state.storage_energy_mwh,
        "certified_seconds": certified_seconds,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    print(f"{certified_seconds} certified seconds. Results written to {args.output}.")


if __name__ == "__main__":
    main()
