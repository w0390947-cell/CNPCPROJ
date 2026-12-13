"""Run a renewable packet through the normal finite feedback and billing entry."""

import argparse
import json
from dataclasses import replace
from hashlib import sha256
from inspect import getfile
from math import fsum, isclose
from pathlib import Path
from time import perf_counter
from typing import Never

from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.single_fleet_execution import display_forecast
from oilfield_energy.bootstrap.adapters.single_fleet_input import (
    prepare_interval_profile,
)
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import (
    RenewablePlanningRequest,
    SegmentedRenewableCorrection,
)
from oilfield_energy.modules.dispatch.highs import solve_segmented_renewable
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import propagate_device_command
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    RenewableHoldSchedule,
    TubeCommand,
)
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import ExternalCycle, SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.contracts import ExecutionPolicy
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.contracts import ResearchSimulationRequest
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import (
    RENEWABLE_REVISION_RELEASE_SECONDS,
    device_model_at,
    finite_purchase_renewable_policy,
    meter_external_minute,
    optimized_execution_bill,
    run_unified_feedback,
    verify_unified_execution,
)
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    ExecutionBill,
    FirmGeneration,
    FleetCheckpoint,
    RenewablePacketProposal,
    RenewableRevisionInput,
    SingleExecution,
    SingleForecastEnvelope,
    UnifiedDomain,
    UnifiedExecution,
)

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--start-minute", type=int, default=0)
    parser.add_argument("--minutes", type=int, default=4)
    parser.add_argument("--packets", type=int, default=1)
    parser.add_argument(
        "--feedback", action="store_true", help="run measured two-second revisions"
    )
    parser.add_argument(
        "--expire-at",
        type=int,
        choices=RENEWABLE_REVISION_RELEASE_SECONDS,
        help="inject a missed deadline at this release",
    )
    parser.add_argument(
        "--missed-releases", type=int, nargs="+", default=[],
        help="miss these release seconds measured from the start of the test window",
    )
    args = parser.parse_args()
    if (args.expire_at is not None or args.missed_releases) and not args.feedback:
        parser.error("--expire-at requires --feedback")
    missed = set(args.missed_releases)
    if args.expire_at is not None:
        missed.add(args.expire_at)
    if any(
        not 0 <= second < min(args.minutes * 60, args.packets * 120)
        or second % 120 not in RENEWABLE_REVISION_RELEASE_SECONDS
        for second in missed
    ):
        parser.error("missed release outside the packet clock")
    source_sha = source_digest()
    experiment_sha = sha256(Path(__file__).read_bytes()).hexdigest()
    optimizer_sha = sha256(
        Path(getfile(solve_segmented_renewable)).read_bytes()
    ).hexdigest()
    versions = research_runtime()
    plan_raw = args.plan.read_bytes()
    case_raw = (args.matched_case / "case.json").read_bytes()
    request_raw = (args.matched_case / "submission.json").read_bytes()
    plan, submission = json.loads(plan_raw), json.loads(request_raw)
    case = NetworkResearchCase.model_validate_json(case_raw)
    request = ResearchSimulationRequest.model_validate(submission["request"])
    full = UnifiedDomain.model_validate(plan["domain"])
    initial = MultiDeviceState.model_validate(plan["initial"])
    model, backup, study, rates = (
        full.devices,
        full.finite_backup,
        case.fleet_profile,
        full.economic_rates,
    )
    start, minutes, packets = args.start_minute, args.minutes, args.packets
    stop = start + minutes
    if (
        not isinstance(model, MultiDeviceModel)
        or backup is None
        or study is None
        or rates is None
        or len(case.network.regions) != 1
        or study.curve_interpolation != "hold"
        or case.device_command_events
        or case.execution_events
        or request.sample_step_seconds != 1
        or request.disturbance is None
        or plan["frozen_revision"] != submission["expected_revision"]
        or not 0 <= start < stop <= len(backup.commands)
        or not 1 <= packets <= minutes // 2
    ):
        raise ValueError(
            "installed packet run requires the matched native frozen single-grid plan"
        )
    region = case.network.regions[0]
    events = profile_energy_events(study, region.id, case.storage_energy_events)
    profile = FleetProfile(
        study, region, submission["expected_revision"], None, (), events
    )
    _, ports, _ = prepare_interval_profile(study, region, energy_events=events)
    network = full.network
    if ports.domain.network != network:
        raise ValueError("installed packet network differs from the retained plan")
    published = display_forecast(profile, network.buses)
    available = {row.id: row.available_mw for row in ports.inputs.renewables}
    policy = SecondInputPolicy(step_seconds=1, **request.disturbance.model_dump())
    state = initial
    for minute, command in enumerate(backup.commands[:stop]):
        if minute == start:
            initial = state
        advanced = propagate_device_command(
            device_model_at(full, minute), state, command
        )
        if not isinstance(advanced, MultiDeviceState):
            raise ValueError("prefix fixture lost storage state identities")
        state = advanced
    tasks = tuple(
        task.model_copy(
            update={
                "deadline_step": minutes,
                "energy_mwh": PowerInterval(
                    low=task.measured_energy(state) - 1e-6,
                    high=task.measured_energy(state) + 1e-6,
                ),
            }
        )
        for task in full.energy_tasks
    )
    domain = (
        full
        if start == 0 and stop == len(backup.commands)
        else UnifiedDomain.model_validate(
            full.model_copy(
                update={
                    "forecasts": full.forecasts[start:stop],
                    "load_changes": full.load_changes[start:stop],
                    "opening_renewable_availability": full.opening_renewable_availability
                    if not start
                    else {},
                    "economic_prices_cny_per_mwh": full.economic_prices_cny_per_mwh[
                        start:stop
                    ],
                    "finite_backup": backup.model_copy(
                        update={
                            "commands": backup.commands[start:stop],
                            "checkpoints": tuple(
                                replace(row, minute=row.minute - start)
                                for row in backup.checkpoints
                                if start < row.minute <= stop
                            ),
                            "purchase_comparison": None,
                        }
                    ),
                    "energy_task": tasks[0] if tasks else None,
                    "additional_energy_tasks": tasks[1:],
                }
            ).model_dump()
        )
    )

    def external(minute: int) -> ExternalCycle:
        return generate_external_cycle(
            published,
            model,
            network.buses,
            start + minute,
            policy=policy,
            availability_by_id=available,
            hold_baseline=True,
            record_closing_load=True,
        ).model_copy(update={"start_second": 60 * minute})

    def observe(minute: int) -> SingleForecastEnvelope:
        row = external(minute).samples[0]
        return SingleForecastEnvelope(
            loads=tuple(
                BoundedBusLoad(
                    bus=bus,
                    p_mw=PowerInterval(low=p, high=p),
                    q_mvar=PowerInterval(low=q, high=q),
                )
                for bus, p, q in zip(
                    network.buses, row.load_p_mw, row.load_q_mvar, strict=True
                )
            ),
            generation=tuple(
                FirmGeneration(
                    resource_id=device.resource_id, minimum_available_mw=value
                )
                for device, value in zip(model.resources, row.available_mw, strict=True)
                if device.kind in ("wind", "pv")
            ),
        )

    def unavailable(_minute: int, _initial: object) -> Never:
        raise ValueError("paired prefix experiment retains the frozen minute plan")

    def solve_open_only(request: RenewablePlanningRequest) -> SegmentedRenewableCorrection | None:
        return solve_segmented_renewable(replace(request, reserve_device_roster=False))

    renewable = finite_purchase_renewable_policy(
        domain,
        published,
        available,
        policy,
        solve_segmented_renewable if args.feedback else solve_open_only,
        profile_start_minute=start,
    )
    if renewable is None:
        raise ValueError(
            "frozen case did not select the finite purchase renewable policy"
        )
    domain = domain.model_copy(update={"finite_purchase_dispatch": True})

    def dispatch(
        minute: int,
        state: MultiDeviceState,
        commands: tuple[TubeCommand, TubeCommand],
    ) -> RenewablePacketProposal | None:
        if minute % 2 or minute >= 2 * packets:
            return None
        proposal = renewable.dispatch(minute, state, commands)
        if proposal is None or args.feedback:
            return proposal
        return proposal.model_copy(
            update={"revision_slots": (), "measurement_bases": None}
        )

    clock_offset = 0.0

    def revise(inputs: RenewableRevisionInput) -> RenewableHoldSchedule | None:
        nonlocal clock_offset
        if 60 * inputs.packet_start_minute + inputs.slot.release_second in missed:
            clock_offset += inputs.slot.budget_seconds + 0.01
            return None
        return renewable.revise(inputs)

    def run(correct: bool) -> UnifiedExecution:
        def progress(completed: int) -> None:
            if completed % 30 == 0 or completed == minutes:
                label = "revised" if correct else "reference"
                print(f"{label} executed {completed}/{minutes} minutes", flush=True)

        return run_unified_feedback(
            domain,
            initial,
            total_steps=minutes,
            update_steps=minutes,
            initial_target=(0.0, 0.0),
            observe=observe,
            propose=unavailable,
            external=external,
            progress=progress,
            renewable_dispatch=dispatch if correct else None,
            renewable_revision=revise if correct and args.feedback else None,
            renewable_clock=lambda: perf_counter() + clock_offset,
        )

    reference = run(False)
    corrected = run(True)
    provenance = {
        "scope": "matched_shaji_native_window_normal_feedback",
        "absolute_start_minute": start,
        "requested_window_minutes": minutes,
        "requested_packets": packets,
        "measured_feedback_enabled": args.feedback,
        "injected_expiry_second": args.expire_at,
        "injected_missed_releases": sorted(missed),
        "plan_sha256": sha256(plan_raw).hexdigest(),
        "case_sha256": sha256(case_raw).hexdigest(),
        "request_sha256": sha256(request_raw).hexdigest(),
        "source_sha256": source_sha,
        "experiment_sha256": experiment_sha,
        "optimizer_sha256": optimizer_sha,
        "runtime_versions": versions,
    }

    def write(report: dict[str, object]) -> None:
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(
                {**provenance, **report}, stream, ensure_ascii=False, allow_nan=False
            )
            stream.write("\n")

    for execution in (reference, corrected):
        verify_unified_execution(
            UnifiedExecution.model_validate_json(execution.model_dump_json())
        )
        if execution.status != "passed":
            write(
                {
                    "reference": reference.model_dump(mode="json"),
                    "corrected": corrected.model_dump(mode="json"),
                }
            )
            raise ValueError(f"installed prefix execution stopped: {execution.reason}")
    adopted_packets = [
        row.step for row in corrected.steps if row.renewable_packet_admission
    ]
    if missed:
        observed_misses = {
            (row.step // 2) * 120 + revision.slot.release_second
            for row in corrected.steps for revision in row.renewable_revisions
            if revision.status == "retained"
            and revision.elapsed_seconds > revision.slot.budget_seconds
            and revision.reason == "renewable revision exceeded its command deadline"
        }
        if not missed <= observed_misses:
            raise ValueError("not all requested missed releases were observed")

    def checkpoint(state: MultiDeviceState, minute: int) -> FleetCheckpoint:
        keys = tuple(resource.resource_id for resource in model.resources)
        return FleetCheckpoint(
            minute=minute,
            storage_energy_by_id_mwh=state.storage_energy_mwh,
            active_power_mw=dict(zip(keys, state.p_mw, strict=True)),
            reactive_power_mvar=dict(zip(keys, state.q_mvar, strict=True)),
        )

    def bill(execution: UnifiedExecution) -> ExecutionBill:
        meter_values: list[float] = []
        for row in execution.steps:
            if row.simulation is None or row.simulation.external is None:
                raise ValueError("installed prefix lost its physical metering path")
            charge = meter_external_minute(
                network,
                model,
                row.simulation.external,
                row.simulation.device,
                domain.economic_prices_cny_per_mwh[row.step],
                rates.storage_throughput_cny_per_mwh,
            )
            meter_values.append(charge.purchased_mwh)
        last = execution.steps[-1].after
        if not isinstance(last, MultiDeviceState):
            raise ValueError("installed prefix lost storage identities")
        wrapped = SingleExecution(
            version="single-execution-v9",
            region=region.id,
            status="unknown",
            storage_enabled=True,
            policy=ExecutionPolicy(
                second_inputs=policy, single_execution_version=domain.version
            ),
            initial_state=checkpoint(initial, 0),
            last_completed_state=checkpoint(last, minutes),
            total_minutes=minutes,
            completed_minutes=minutes,
            unified=execution,
        )
        actual = optimized_execution_bill(
            wrapped,
            domain.economic_prices_cny_per_mwh,
            1,
            rates.storage_throughput_cny_per_mwh,
        )
        if actual.full_period_purchased_mwh is None or not isclose(
            actual.full_period_purchased_mwh,
            fsum(meter_values),
            rel_tol=0,
            abs_tol=1e-12,
        ):
            raise ValueError(
                "normal result billing differs from independent native-minute metering"
            )
        return actual

    base_bill, held_bill = bill(reference), bill(corrected)

    write(
        {
            "adopted_packet_start_minutes": tuple(
                start + minute for minute in adopted_packets
            ),
            "reference_purchased_mwh": base_bill.full_period_purchased_mwh,
            "corrected_purchased_mwh": held_bill.full_period_purchased_mwh,
            "reference_bill": base_bill.model_dump(mode="json"),
            "corrected_bill": held_bill.model_dump(mode="json"),
            "reference": reference.model_dump(mode="json"),
            "corrected": corrected.model_dump(mode="json"),
        }
    )


if __name__ == "__main__":
    main()
