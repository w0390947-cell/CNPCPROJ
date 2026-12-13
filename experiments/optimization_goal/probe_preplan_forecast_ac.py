"""Check opening renewable preplans using only published forecasts and their domains."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from oilfield_energy.bootstrap.adapters.single_fleet_execution import display_forecast
from oilfield_energy.bootstrap.adapters.single_fleet_input import (
    prepare_interval_profile,
)
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import (
    certify_ac_box,
    certify_sampled_ac_window,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.modules.resources.api import (
    propagate_device_command,
    sample_device_path,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
)
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import (
    PublishedProfileAxes,
    device_model_at,
    renewable_net_demand,
)
from oilfield_energy.workflows.single_execution.contracts import (
    PublishedMinuteBounds,
    UnifiedDomain,
    ValueRows,
)

from .segmented_renewable_return import select_segmented_renewable_correction


def forecast_network_check(
    network: RadialEnvelope,
    bus_positions: tuple[int, ...],
    states: tuple[MultiDeviceState, ...],
    first: PublishedMinuteBounds,
    second: PublishedMinuteBounds,
    incoming: PublishedMinuteBounds,
    axes: tuple[int, ...],
    additions: ValueRows,
    start_minute: int,
) -> list[dict[str, object]]:
    """Verify both sides of each holding boundary under the published uncertainty."""
    feeders = tuple(
        i for i, b in enumerate(network.branches) if b.parent == network.slack
    )
    results: list[dict[str, object]] = []
    for minute, (forecast, successor) in enumerate(
        ((first, second), (second, incoming))
    ):
        offset = minute * 60
        points = tuple(
            renewable_net_demand(bus_positions, state, p, q, axes, addition)
            for state, p, q, addition in zip(
                states[offset : offset + 61],
                forecast.active,
                forecast.reactive,
                additions[offset : offset + 61],
                strict=True,
            )
        )
        minima: dict[int, float] = {}
        rejected: list[dict[str, int | str]] = []
        certified = 0

        def check(begin: int, end: int) -> None:
            nonlocal certified
            p, q = zip(*points[begin : end + 1], strict=True)
            proof = certify_sampled_ac_window(network, p, q)
            if proof.certified:
                by_point = tuple(
                    receiving_active_lower_bounds(
                        network, row, row, proof.branch_current_pu_bounds
                    )
                    for row in p
                )
                bounds = {i: min(row[i] for row in by_point) for i in feeders}
                if all(bound > 0 for bound in bounds.values()):
                    for i, bound in bounds.items():
                        minima[i] = min(minima.get(i, bound), bound)
                    certified += end - begin
                    return
            if end - begin == 1:
                rejected.append(
                    {
                        "second": begin,
                        "reason": proof.reason or "receiving direction unproven",
                    }
                )
                return
            middle = (begin + end) // 2
            check(begin, middle)
            check(middle, end)

        for begin in range(0, 60, 15):
            check(begin, begin + 15)
        p, q = renewable_net_demand(
            bus_positions,
            states[offset + 60],
            successor.active[0],
            successor.reactive[0],
            axes,
            additions[offset + 60],
        )
        proof = certify_ac_box(network, p, q)
        receiving = (
            receiving_active_lower_bounds(network, p, p, proof.branch_current_pu_bounds)
            if proof.certified
            else None
        )
        results.append(
            {
                "minute": start_minute + minute,
                "certified_intervals": certified,
                "unproven": rejected,
                "receiving_lower_mw": minima,
                "incoming_ac": proof.certified,
                "incoming_reason": proof.reason,
                "incoming_receiving_lower_mw": None
                if receiving is None
                else {i: receiving[i] for i in feeders},
            }
        )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--packet-start", type=int, action="append", required=True)
    args = parser.parse_args()
    raw = args.plan.read_bytes()
    plan = json.loads(raw)
    domain = UnifiedDomain.model_validate(plan["domain"])
    case_raw = (args.matched_case / "case.json").read_bytes()
    request_raw = (args.matched_case / "submission.json").read_bytes()
    case = NetworkResearchCase.model_validate_json(case_raw)
    request = json.loads(request_raw)
    model, backup, study = domain.devices, domain.finite_backup, case.fleet_profile
    windows: list[int] = args.packet_start
    if (
        not isinstance(model, MultiDeviceModel)
        or backup is None
        or study is None
        or study.curve_interpolation != "hold"
        or case.execution_events
        or case.device_command_events
        or request["request"]["sample_step_seconds"] != 1
        or len(case.network.regions) != 1
        or plan["frozen_revision"] != request["expected_revision"]
        or any(start < 0 or start + 2 >= len(backup.commands) for start in windows)
    ):
        raise ValueError(
            "forecast screen requires the matched native held case and complete packet windows"
        )
    region = case.network.regions[0]
    events = profile_energy_events(study, region.id, case.storage_energy_events)
    profile = FleetProfile(
        study, region, request["expected_revision"], None, (), events
    )
    _, ports, _ = prepare_interval_profile(study, region, energy_events=events)
    network = domain.network
    if network != ports.domain.network:
        raise ValueError("forecast screen network differs from the retained plan")
    published = display_forecast(profile, network.buses)
    load_p = {axis.bus_id: axis.values for axis in published.load_p}
    load_q = {axis.bus_id: axis.values for axis in published.load_q}
    forecasts = PublishedProfileAxes(
        tuple(load_p[bus] for bus in network.buses),
        tuple(load_q[bus] for bus in network.buses),
        {row.id: row.available_mw for row in ports.inputs.renewables},
        published.start.hour * 3600
        + published.start.minute * 60
        + published.start.second,
        study.step_minutes,
    )
    policy = SecondInputPolicy(step_seconds=1, **request["request"]["disturbance"])
    positions = tuple(network.buses.index(row.bus) for row in model.resources)
    knots = (
        0,
        3,
        5,
        10,
        15,
        20,
        25,
        30,
        33,
        36,
        40,
        44,
        49,
        52,
        56,
        60,
        63,
        65,
        70,
        75,
        80,
        85,
        90,
        93,
        96,
        100,
        104,
        109,
        112,
        116,
        120,
    )
    required = {minute for start in windows for minute in (start, start + 1)}
    state = MultiDeviceState.model_validate(plan["initial"])
    traces: dict[int, tuple[MultiDeviceState, ...]] = {}
    for minute, command in enumerate(backup.commands[: max(required) + 1]):
        minute_model = device_model_at(domain, minute)
        if not isinstance(minute_model, MultiDeviceModel):
            raise ValueError(
                "forecast screen requires identified device and storage axes"
            )
        if minute in required:
            trace = sample_device_path(minute_model, state, command, step_seconds=1)
            if not isinstance(trace, MultiDevicePathTrace):
                raise ValueError("forecast screen requires identified path samples")
            traces[minute] = tuple(sample.state for sample in trace.samples)
        state = propagate_device_command(minute_model, state, command)
    results: list[dict[str, object]] = []
    for start in windows:
        started = perf_counter()
        first, second, incoming = (
            forecasts.minute(start + i, model, policy) for i in range(3)
        )
        states = traces[start][:-1] + traces[start + 1]
        # Both sides of the shared second constrain the prospective correction.
        available_boundary = tuple(
            map(
                min,
                zip(
                    first.available_lower_mw[-1],
                    second.available_lower_mw[0],
                    strict=True,
                ),
            )
        )
        available = (
            *first.available_lower_mw[:-1],
            available_boundary,
            *second.available_lower_mw[1:],
        )
        p = first.active[:-1] + second.active
        q = first.reactive[:-1] + second.reactive
        proposal = select_segmented_renewable_correction(
            network,
            model,
            states,
            available,
            tuple(tuple(x.low for x in row) for row in p),
            seconds=knots,
            receiving_margin_mw=0.004,
            use_firm_command_limit=False,
            load_q_lower_mvar=tuple(tuple(x.low for x in row) for row in q),
        )
        retained = forecast_network_check(
            network, positions, states, first, second, incoming, (), ((),) * 121, start
        )
        result: dict[str, object] = {"start_minute": start, "retained": retained}
        if proposal is not None:
            result["forecast_candidate"] = forecast_network_check(
                network,
                positions,
                states,
                first,
                second,
                incoming,
                proposal.axes,
                proposal.sample_additions(),
                start,
            )
            result["added_renewable_left_sample_mwh"] = proposal.left_sample_energy_mwh
        result["elapsed_seconds"] = perf_counter() - started
        results.append(result)
    report = {
        "scope": "published_forecast_only_shaji_preplan_whole_box_ac_screen",
        "plan_sha256": sha256(raw).hexdigest(),
        "case_sha256": sha256(case_raw).hexdigest(),
        "request_sha256": sha256(request_raw).hexdigest(),
        "source_sha256": source_digest(),
        "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "receiving_margin_mw": 0.004,
        "knots": knots,
        "results": results,
    }
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
