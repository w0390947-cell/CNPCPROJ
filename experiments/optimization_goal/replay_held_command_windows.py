"""Reconstruct archived held commands with the installed model, AC checks, and meter."""

import argparse
import json
from hashlib import sha256
from math import isclose
from pathlib import Path

from oilfield_energy.bootstrap.adapters.single_fleet_execution import display_forecast
from oilfield_energy.bootstrap.adapters.single_fleet_input import prepare_interval_profile
from oilfield_energy.modules.resources.api import (
    execute_available_path,
    point_box,
    propagate_device_command,
    replay_renewable_held_minute,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
    RenewableHoldSchedule,
)
from oilfield_energy.modules.studies.api import (
    generate_external_cycle,
    verify_renewable_held_network,
)
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.contracts import ResearchSimulationRequest
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import device_model_at, meter_external_minute
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

from .verified_renewable_replays import VerifiedRenewablePacket


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw_plan, raw_case, raw_request, raw_archive = (
        path.read_bytes()
        for path in (
            args.plan,
            args.matched_case / "case.json",
            args.matched_case / "submission.json",
            args.archive,
        )
    )
    inputs = dict(
        zip(
            ("plan_sha256", "case_sha256", "request_sha256"),
            (sha256(raw).hexdigest() for raw in (raw_plan, raw_case, raw_request)),
            strict=True,
        )
    )
    plan, submission, archive = map(json.loads, (raw_plan, raw_request, raw_archive))
    case = NetworkResearchCase.model_validate_json(raw_case)
    request = ResearchSimulationRequest.model_validate(submission["request"])
    study = case.fleet_profile
    if (
        study is None
        or len(case.network.regions) != 1
        or case.device_command_events
        or case.execution_events
        or request.sample_step_seconds != 1
        or request.disturbance is None
        or archive["packet_minutes"] != 2
        or plan["frozen_revision"] != submission["expected_revision"]
        or any(archive[key] != value for key, value in inputs.items())
    ):
        raise ValueError("archive differs from the frozen, captured single-grid case")
    region = case.network.regions[0]
    domain = UnifiedDomain.model_validate(plan["domain"])
    initial = MultiDeviceState.model_validate(plan["initial"])
    installed, backup, rates = domain.devices, domain.finite_backup, domain.economic_rates
    if (
        not isinstance(installed, MultiDeviceModel)
        or backup is None
        or rates is None
        or domain.research.forecast_interpolation != "hold"
        or len(backup.commands) != study.periods * study.step_minutes
    ):
        raise ValueError("replay requires the original minute plan and economic rates")
    packets = tuple(VerifiedRenewablePacket.model_validate(row) for row in archive["verified"])
    starts = tuple(packet.minute for packet in packets)
    if (
        not starts
        or starts != tuple(sorted(set(starts)))
        or any(not 0 <= minute < len(backup.commands) - 1 or minute % 2 for minute in starts)
    ):
        raise ValueError("replay requires ordered, nonoverlapping two-minute packets")
    energy_events = profile_energy_events(study, region.id, case.storage_energy_events)
    _, ports, _ = prepare_interval_profile(study, region, energy_events=energy_events)
    network = domain.network
    if ports.domain.network != network:
        raise ValueError("replay network differs from the frozen case")
    profile = FleetProfile(study, region, submission["expected_revision"], None, (), energy_events)
    published = display_forecast(profile, network.buses)
    available = {device.id: device.available_mw for device in ports.inputs.renewables}
    policy = SecondInputPolicy(step_seconds=1, **request.disturbance.model_dump())
    state = initial
    cursor = 0
    results: list[dict[str, object]] = []
    for packet in packets:
        correction = packet.correction
        if (
            correction is None
            or packet.certified_intervals != 120
            or packet.corrected_purchase_mwh is None
        ):
            raise ValueError(f"packet {packet.minute} has no held commands and observed meter")
        schedule = RenewableHoldSchedule(
            resource_ids=correction.resource_ids,
            seconds=correction.seconds,
            commands=correction.commands,
        )
        while cursor < packet.minute:
            state = propagate_device_command(
                device_model_at(domain, cursor), state, backup.commands[cursor]
            )
            if not isinstance(state, MultiDeviceState):
                raise ValueError("reference plan lost the per-device state")
            cursor += 1
        preceding: MultiDeviceState | None = None
        minima: dict[int, float] = {}
        purchased = 0.0
        reference_purchase = 0.0
        for offset in (0, 60):
            model = device_model_at(domain, cursor)
            external = generate_external_cycle(
                published,
                installed,
                network.buses,
                cursor,
                policy=policy,
                availability_by_id=available,
                hold_baseline=True,
                record_closing_load=True,
            )
            observed = tuple(sample.available_mw for sample in external.samples)
            reference = execute_available_path(
                model, state, backup.commands[cursor], observed, step_seconds=1
            )
            if not isinstance(reference, MultiDevicePathTrace):
                raise ValueError("reference plan lost the native per-device path")
            actual = replay_renewable_held_minute(
                installed, reference, observed, schedule, offset, preceding
            )
            evidence = verify_renewable_held_network(installed, network, actual, external)
            if not evidence.certified:
                raise ValueError(f"minute {cursor} native AC: {evidence.failure}")
            for branch, bound in evidence.feeder_receiving_lower_mw.items():
                minima[branch] = min(minima.get(branch, bound), bound)
            price = domain.economic_prices_cny_per_mwh[cursor]
            purchased += meter_external_minute(
                network,
                installed,
                external,
                actual,
                price,
                rates.storage_throughput_cny_per_mwh,
            ).purchased_mwh
            reference_purchase += meter_external_minute(
                network,
                installed,
                external,
                reference,
                price,
                rates.storage_throughput_cny_per_mwh,
            ).purchased_mwh
            preceding = actual.samples[-1].state
            state = reference.samples[-1].state
            backup.check_energy(cursor + 1, point_box(preceding))
            cursor += 1
        if (
            preceding != state
            or packet.reference_purchase_mwh is None
            or not isclose(purchased, packet.corrected_purchase_mwh, rel_tol=0, abs_tol=1e-9)
            or not isclose(
                reference_purchase, packet.reference_purchase_mwh, rel_tol=0, abs_tol=1e-9
            )
            or {str(branch) for branch in minima} != packet.receiving_lower_mw.keys()
        ):
            raise ValueError(
                f"packet {packet.minute} disagrees with the independent archived meter or terminal"
            )
        results.append(
            {
                "minute": packet.minute,
                "certified_intervals": 120,
                "minimum_receiving_mw": minima,
                "reference_purchased_mwh": reference_purchase,
                "corrected_purchased_mwh": purchased,
                "corrected_meter_delta_mwh": purchased - packet.corrected_purchase_mwh,
                "terminal_state_exact": True,
            }
        )
        print(f"Certified held command packet {packet.minute}", flush=True)
    result = {
        "scope": "installed_offline_held_command_replay",
        **inputs,
        "archive_sha256": sha256(raw_archive).hexdigest(),
        "packets": results,
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
