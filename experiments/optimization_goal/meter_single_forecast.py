"""Meter a frozen single-grid backup with optional native closed-loop verification."""

import argparse
import json
from collections.abc import Generator, Sequence
from datetime import datetime
from gzip import GzipFile
from hashlib import file_digest, sha256
from math import fsum
from pathlib import Path

from oilfield_energy.bootstrap.adapters.single_fleet_execution import display_forecast
from oilfield_energy.bootstrap.adapters.single_fleet_input import (
    prepare_interval_profile,
)
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower
from oilfield_energy.modules.dispatch.highs import solve_segmented_renewable
from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    DailyPowerFactorLine,
    ExecutionNetworkMonitor,
    metered_receiving_branches,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACPointObservation,
    ExecutionNetworkFinding,
    ExecutionNetworkStop,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.api import execute_available_path, point_box
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
)
from oilfield_energy.modules.studies.api import (
    generate_external_cycle,
    simulate_execution_path,
)
from oilfield_energy.modules.studies.contracts import ExternalCycle, SecondInputPolicy
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.contracts import ResearchSimulationRequest
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import (
    device_model_at,
    execution_bill,
    finite_purchase_renewable_policy,
    meter_external_minute,
)
from oilfield_energy.workflows.single_execution.contracts import (
    ExecutionCharges,
    UnifiedDomain,
)

from .archived_renewable_command_audit import (
    RenewableCommandMinuteAudit,
    audit_renewable_minute_commands,
)
from .replay_single_linear import downstream_buses, minimum_net_demand
from .segmented_renewable_return import sample_knot_additions
from .single_native_replay import SingleNativeMinute, SingleNativeReplay
from .verified_renewable_replays import (
    ArchivedRenewableCorrection,
    load_verified_renewable_day,
)


class ReceivingDirectionMeter(DailyLineMeter):
    """Retain the time and depth of each root-side receiving violation."""

    def __init__(
        self,
        lines: tuple[DailyPowerFactorLine, ...],
        network: RadialEnvelope,
        branch_ids: tuple[str, ...],
        start: datetime,
        minutes: int,
    ) -> None:
        super().__init__(lines, network, branch_ids, start, minutes)
        receiving_roots = {
            (key, network.buses[branch.child]): index
            for index, (key, branch) in enumerate(
                zip(branch_ids, network.branches, strict=True)
            )
            if branch.parent == network.slack
        }
        self._roots = {
            line.branch_id: receiving_roots[line.flow_branch_id, line.station_bus]
            for line in lines
            if line.parallel_meter is None
            and (line.flow_branch_id, line.station_bus) in receiving_roots
        }
        self.export_minutes: dict[str, list[dict[str, int | float]]] = {
            key: [] for key in self._roots
        }
        self.pcc_signed_mwh: list[float] = []

    def record(
        self, minute: int, observations: Sequence[tuple[ACPointObservation, float]]
    ) -> None:
        super().record(minute, observations)
        self.pcc_signed_mwh.append(
            fsum(point.pcc_p_mw * hours for point, hours in observations)
        )
        interval = 60 / len(observations)
        for branch_id, index in self._roots.items():
            negatives = [
                (i, flow.receiving_p_mw[index])
                for i, (flow, _) in enumerate(observations)
                if flow.receiving_p_mw[index] < 0
            ]
            if negatives:
                self.export_minutes[branch_id].append(
                    {
                        "minute": minute + 1,
                        "first_second": negatives[0][0] * interval,
                        "minimum_mw": min(power for _, power in negatives),
                        "export_samples": len(negatives),
                    }
                )


def apply_archived_renewable_path(
    model: MultiDeviceModel,
    trace: MultiDevicePathTrace,
    external: ExternalCycle,
    correction: ArchivedRenewableCorrection | None,
    offset_seconds: int = 0,
) -> MultiDevicePathTrace:
    """Meter the frozen, AC-verified path without changing storage, Q or retained knots."""
    if trace.interventions:
        raise ValueError(
            "reference device response differs from the verified renewable path"
        )
    if correction is None:
        return trace
    axis_by_id = {device.resource_id: i for i, device in enumerate(model.resources)}
    if not set(correction.resource_ids).issubset(axis_by_id):
        raise ValueError("archived correction refers to an unknown renewable resource")
    axes = tuple(axis_by_id[key] for key in correction.resource_ids)
    if any(model.resources[i].kind not in ("wind", "pv") for i in axes):
        raise ValueError("archived correction changes a nonrenewable resource")
    samples = list(trace.samples)
    points = sample_knot_additions(correction.seconds, correction.additions_at_knots_mw)
    additions = points[offset_seconds : offset_seconds + len(samples)]
    for k, (sample, observed, change) in enumerate(
        zip(trace.samples, external.samples, additions, strict=True)
    ):
        if not any(change):
            continue
        active = list(sample.state.p_mw)
        for i, adjustment in zip(axes, change, strict=True):
            active[i] += adjustment
            if not 0 <= active[i] <= observed.available_mw[i]:
                raise ValueError(
                    "archived renewable correction exceeds observed availability"
                )
        samples[k] = sample.model_copy(
            update={"state": sample.state.model_copy(update={"p_mw": tuple(active)})}
        )
    return trace.model_copy(update={"samples": tuple(samples)})


def recorded_minutes(path: Path, count: int, digest: str) -> Generator[SingleNativeMinute, None, None]:
    """Require a complete pinned prefix, including the final member's CRC."""
    with path.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != digest:
            raise ValueError("recorded prefix digest differs")
        source.seek(0)
        with GzipFile(fileobj=source) as stream:
            for minute in range(count):
                line = stream.readline()
                if not line.endswith(b"\n") or (minute + 1 == count and stream.read(1)):
                    raise ValueError("recorded prefix length differs")
                yield SingleNativeMinute.model_validate_json(line)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--replay-prefix", nargs=3, metavar=("ARCHIVE", "MINUTES", "SHA256"),
        help="recompute a complete recorded prefix before dispatching fresh packets",
    )
    parser.add_argument(
        "--verify-native-continuation",
        action="store_true",
        help="run the finite backup with actual native observations and archive each proof",
    )
    parser.add_argument(
        "--native-prefix-minutes",
        type=int,
        help="verify only the first N minutes, retaining the complete original forecast and task",
    )
    parser.add_argument(
        "--installed-renewable-feedback",
        action="store_true",
        help="run the installed two-minute policy while streaming native audit rows",
    )
    parser.add_argument(
        "--installed-renewable-margin-mw",
        type=float,
        help="set the planning margin for this installed-policy research replay",
    )
    parser.add_argument(
        "--verified-renewable-replays",
        nargs="+",
        type=Path,
        help="meter saved renewable corrections whose AC proofs cover the frozen day",
    )
    parser.add_argument(
        "--verified-point-prefix-minutes",
        type=int,
        help="meter an initial part of a completely archived day for a short check",
    )
    parser.add_argument(
        "--audit-held-renewable-commands",
        action="store_true",
        help="independently reconstruct the command response of the saved renewable corrections",
    )
    parser.add_argument(
        "--interval-window",
        nargs=2,
        type=int,
        action="append",
        default=[],
        metavar=("START", "STOP"),
        help="also certify native AC intervals in a zero-based half-open minute window",
    )
    args = parser.parse_args()
    code_hash = source_digest()
    experiment_hash = sha256(Path(__file__).read_bytes()).hexdigest()
    raw = args.plan.read_bytes()
    plan = json.loads(raw)
    frozen = (args.matched_case / "case.json").read_bytes()
    case = NetworkResearchCase.model_validate_json(frozen)
    submission_raw = (args.matched_case / "submission.json").read_bytes()
    submitted = json.loads(submission_raw)
    study = case.fleet_profile
    if (
        study is None
        or len(case.network.regions) != 1
        or plan["frozen_revision"] != submitted["expected_revision"]
        or case.device_command_events
    ):
        raise ValueError(
            "point replay requires one matching frozen case without command overrides"
        )
    region = case.network.regions[0]
    domain = UnifiedDomain.model_validate(plan["domain"])
    state = MultiDeviceState.model_validate(plan["initial"])
    backup = domain.finite_backup
    rates = domain.economic_rates
    if backup is None or rates is None:
        raise ValueError(
            "point replay requires a finite backup and frozen economic rates"
        )
    minutes = len(backup.commands)
    if minutes != study.periods * study.step_minutes:
        raise ValueError("point replay plan does not cover the original clock")
    if any(not 0 <= start < stop <= minutes for start, stop in args.interval_window):
        parser.error("every interval window must lie within the frozen clock")
    interval_minutes = {
        k for start, stop in args.interval_window for k in range(start, stop)
    }
    if args.verify_native_continuation and interval_minutes:
        parser.error("native continuation already verifies each executed interval")
    if args.installed_renewable_feedback and not args.verify_native_continuation:
        parser.error("installed feedback requires native controller verification")
    if args.installed_renewable_margin_mw is not None and not args.installed_renewable_feedback:
        parser.error("the planning margin applies to installed renewable feedback")
    prefix = args.native_prefix_minutes
    if prefix is not None and (
        not args.verify_native_continuation or not 1 <= prefix <= minutes
    ):
        parser.error(
            "a native prefix requires controller verification and an in-range clock"
        )
    verified_paths: tuple[Path, ...] = tuple(args.verified_renewable_replays or ())
    verified_prefix: int | None = args.verified_point_prefix_minutes
    if verified_paths and (args.verify_native_continuation or interval_minutes):
        parser.error(
            "archived renewable corrections use the independent point-metering mode"
        )
    if verified_prefix is not None and (
        not verified_paths or not 1 <= verified_prefix <= minutes
    ):
        parser.error(
            "a verified point prefix requires a complete, matching day archive"
        )
    if args.audit_held_renewable_commands and not verified_paths:
        parser.error(
            "the held command audit requires matching verified renewable replays"
        )
    replay_minutes = verified_prefix or prefix or minutes
    restored = 0
    digest = ""
    prior = None
    if args.replay_prefix:
        path, length, digest = args.replay_prefix
        restored = int(length)
        if not args.installed_renewable_feedback or not 0 < restored <= replay_minutes:
            parser.error("a recorded prefix needs installed feedback and an in-range length")
        prior = recorded_minutes(Path(path), restored, digest)

    request = ResearchSimulationRequest.model_validate(submitted["request"])
    if (
        interval_minutes or args.verify_native_continuation or verified_paths
    ) and request.sample_step_seconds != 1:
        parser.error(
            f"the interval audit requires a native one-second sample clock, received {request.sample_step_seconds}"
        )
    if request.disturbance is None:
        raise ValueError(
            "matched point replay requires the original disturbance settings"
        )
    sampling = SecondInputPolicy(
        step_seconds=request.sample_step_seconds, **request.disturbance.model_dump()
    )
    energy_events = profile_energy_events(study, region.id, case.storage_energy_events)
    profile = FleetProfile(
        study,
        region,
        submitted["expected_revision"],
        None,
        case.execution_events,
        energy_events,
    )
    _, ports, identity = prepare_interval_profile(
        study, region, energy_events=energy_events
    )
    if ports.domain.network != domain.network:
        raise ValueError("point replay network differs from the frozen case")
    network = domain.network
    verified_day = (
        load_verified_renewable_day(
            verified_paths,
            plan_sha256=sha256(raw).hexdigest(),
            case_sha256=sha256(frozen).hexdigest(),
            count=minutes,
            request_sha256=sha256(submission_raw).hexdigest(),
        )
        if verified_paths
        else None
    )
    if verified_day is not None and (
        not isinstance(domain.devices, MultiDeviceModel)
        or case.execution_events
        or domain.research.forecast_interpolation != "hold"
        or set(verified_day.receiving_lower_mw)
        != {
            str(i)
            for i, branch in enumerate(network.branches)
            if branch.parent == network.slack
        }
    ):
        raise ValueError(
            "archived corrections do not cover the fixed native network and its incoming lines"
        )
    published = display_forecast(profile, network.buses)
    availability = {
        device.id: device.available_mw for device in ports.inputs.renewables
    }
    replay = None
    if args.verify_native_continuation:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        if args.output.exists():
            raise FileExistsError(args.output)
        if not domain.research.recertify_forecast_excursions:
            raise ValueError(
                "native replay requires the captured-profile forecast assessment"
            )
        renewable = None
        if args.installed_renewable_feedback:
            if case.execution_events:
                raise ValueError("installed feedback requires the original held profile without overrides")
            receiving = metered_receiving_branches(
                network, identity.branch_ids, study.daily_power_factor_lines,
            )
            if receiving and not backup.required_receiving_branches:
                domain = domain.model_copy(update={"finite_backup": backup.model_copy(update={
                    "required_receiving_branches": receiving,
                })})
            renewable = finite_purchase_renewable_policy(
                domain, published, availability, sampling, solve_segmented_renewable,
                receiving_margin_mw=args.installed_renewable_margin_mw,
            )
            if renewable is None:
                raise ValueError("the input does not support installed finite purchase feedback")
            domain = domain.model_copy(update={"finite_purchase_dispatch": True})
        replay = SingleNativeReplay(
            domain, state, args.output.with_suffix(".native-steps.jsonl.gz"), renewable,
        )
    line_meter = ReceivingDirectionMeter(
        study.daily_power_factor_lines,
        network,
        identity.branch_ids,
        study.start,
        minutes,
    )
    subtrees = downstream_buses(network)
    device_positions = tuple(
        network.buses.index(row.bus) for row in domain.devices.resources
    )
    receiving_axes = {
        identity.branch_ids[b]: (
            subtrees[b],
            tuple(i for i, bus in enumerate(device_positions) if bus in subtrees[b]),
        )
        for b, branch in enumerate(network.branches)
        if branch.parent == network.slack
    }
    monitor = ExecutionNetworkMonitor(
        network,
        identity.branch_ids,
        sample_seconds=sampling.step_seconds,
        power_factor_warning=0.9,
    )
    charges: list[ExecutionCharges] = []
    wind_pv = tuple(
        i for i, r in enumerate(domain.devices.resources) if r.kind in ("wind", "pv")
    )
    storage = tuple(
        i for i, r in enumerate(domain.devices.resources) if r.kind == "storage"
    )
    other_axes = tuple(
        i
        for i in range(len(domain.devices.resources))
        if i not in wind_pv and i not in storage
    )
    energy: dict[str, list[float]] = {}
    sample_hours = sampling.step_seconds / 3600
    clipped_samples = 0
    interval_audit: list[dict[str, object]] = []
    stop: ExecutionNetworkStop | None = None
    continuous_receiving: dict[str, list[float]] = {
        branch: [] for branch in receiving_axes
    }
    native_intervals = 0
    commanded_differently = 0
    adopted_packets = 0
    adopted_revisions = 0
    retained_revisions = 0
    previous_corrected_end: MultiDeviceState | None = None
    held_endpoint: MultiDeviceState | None = None
    held_audits: list[RenewableCommandMinuteAudit] = []
    held_packet_terminal_audits: list[RenewableCommandMinuteAudit] = []
    for minute, command in enumerate(backup.commands[:replay_minutes]):
        model = device_model_at(domain, minute)
        external = generate_external_cycle(
            published,
            domain.devices,
            network.buses,
            minute,
            policy=sampling,
            availability_by_id=availability,
            execution_events=case.execution_events,
            hold_baseline=domain.research.forecast_interpolation == "hold",
            record_closing_load=True,
        )
        if replay is not None:
            try:
                if prior is not None and minute < restored:
                    row = replay.advance(external, recorded=next(prior))
                    if minute + 1 == restored:
                        prior.close()
                        if replay.controller.renewable_packet_active:
                            raise ValueError("cannot resume within a pending renewable packet")
                        print(f"Recomputed {restored} archived minutes", flush=True)
                else:
                    row = replay.advance(external)
            except ValueError as error:
                if minute < restored:
                    raise
                stop = ExecutionNetworkStop(
                    stage="execution",
                    at=ExecutionNetworkFinding(minute=minute, reason=str(error)),
                )
                break
            simulation = row.simulation
            if simulation is None or len(simulation.interval_certified) != 60:
                raise ValueError(
                    "native replay did not return the original interval clock"
                )
            if row.external_continuation != "certified" or not all(
                simulation.interval_certified
            ):
                issue = ExecutionNetworkFinding(
                    minute=minute,
                    reason=row.external_failure
                    or simulation.failure
                    or "native continuation not certified",
                )
                monitor.record_noncertification(issue)
                stop = ExecutionNetworkStop(stage="execution", at=issue)
                break
            native_intervals += len(simulation.interval_certified)
            commanded_differently += int(row.command != command)
            adopted_packets += int(row.renewable_packet_admission is not None)
            adopted_revisions += sum(revision.status == "adopted" for revision in row.renewable_revisions)
            retained_revisions += sum(revision.status == "retained" for revision in row.renewable_revisions)
            for branch, (buses, axes) in receiving_axes.items():
                continuous_receiving[branch].append(
                    lower(minimum_net_demand(simulation, buses, axes))
                )
            trace = simulation.device
        elif minute in interval_minutes:
            opening = external.samples[0]
            simulation = simulate_execution_path(
                model,
                state,
                command,
                network,
                tuple(PowerInterval(low=x, high=x) for x in opening.load_p_mw),
                tuple(PowerInterval(low=x, high=x) for x in opening.load_q_mvar),
                start_seconds=minute * 60,
                context_id=domain.context_id,
                external=external,
            )
            trace = simulation.device
            interval_audit.append(
                {
                    "minute": minute,
                    "requested_intervals": 60,
                    "certified_intervals": sum(simulation.interval_certified),
                    "failure": simulation.failure or None,
                    "minimum_receiving_lower_mw": {
                        branch: lower(minimum_net_demand(simulation, buses, axes))
                        for branch, (buses, axes) in receiving_axes.items()
                    },
                }
            )
        else:
            trace = execute_available_path(
                model,
                state,
                command,
                tuple(sample.available_mw for sample in external.samples),
                step_seconds=sampling.step_seconds,
            )
        reference_end = trace.samples[-1].state
        if verified_day is not None:
            if not isinstance(model, MultiDeviceModel) or not isinstance(
                trace, MultiDevicePathTrace
            ):
                raise ValueError(
                    "archived corrections require per-device native points"
                )
            packet_index, offset_minutes = divmod(minute, verified_day.packet_minutes)
            correction = verified_day.packets[packet_index].correction
            trace = apply_archived_renewable_path(
                model,
                trace,
                external,
                correction,
                offset_seconds=offset_minutes * 60,
            )
            if args.audit_held_renewable_commands and correction is not None:
                assert isinstance(domain.devices, MultiDeviceModel)
                try:
                    audit = audit_renewable_minute_commands(
                        domain.devices,
                        trace,
                        external,
                        correction,
                        offset_minutes * 60,
                        held_endpoint if offset_minutes else None,
                    )
                except ValueError as error:
                    raise ValueError(
                        f"renewable command replay minute {minute}: {error}"
                    ) from error
                held_audits.append(audit)
                held_endpoint = audit.endpoint
                if offset_minutes + 1 == verified_day.packet_minutes:
                    held_packet_terminal_audits.append(audit)
            if (
                previous_corrected_end is not None
                and trace.samples[0].state != previous_corrected_end
            ):
                raise ValueError(
                    "archived renewable trajectory is discontinuous at a minute boundary"
                )
            previous_corrected_end = trace.samples[-1].state
        after = trace.samples[-1].state
        if not isinstance(after, MultiDeviceState):
            raise ValueError("point replay must retain the identified storage axis")
        backup.check_energy(minute + 1, point_box(after))
        try:
            charge = meter_external_minute(
                network,
                model,
                external,
                trace,
                domain.economic_prices_cny_per_mwh[minute],
                rates.storage_throughput_cny_per_mwh,
                line_meter=line_meter,
                network_monitor=monitor,
            )
        except (ValueError, ArithmeticError) as error:
            if replay is None:
                raise
            finding = monitor.missing.get(minute) or ExecutionNetworkFinding(
                minute=minute,
                reason=str(error),
            )
            stop = ExecutionNetworkStop(stage="execution", at=finding)
            break
        charges.append(charge)
        if not isinstance(reference_end, MultiDeviceState):
            raise ValueError(
                "reference endpoint lacks the identified device and storage axes"
            )
        state = reference_end
        clipped_samples += len(trace.interventions)
        observed = external.samples[:-1]
        powers = tuple(sample.state.p_mw for sample in trace.samples[:-1])
        load = fsum(fsum(sample.load_p_mw) for sample in observed) * sample_hours
        available = (
            fsum(sample.available_mw[i] for sample in observed for i in wind_pv)
            * sample_hours
        )
        firm = (
            fsum(
                min(sample.available_mw[i], model.resources[i].p.high)
                for sample in observed
                for i in wind_pv
            )
            * sample_hours
        )
        renewable = fsum(p[i] for p in powers for i in wind_pv) * sample_hours
        charged = fsum(max(0, -p[i]) for p in powers for i in storage) * sample_hours
        discharged = fsum(max(0, p[i]) for p in powers for i in storage) * sample_hours
        other = fsum(p[i] for p in powers for i in other_axes) * sample_hours
        received = line_meter.pcc_signed_mwh[-1]
        losses = fsum((received, -load, renewable, discharged, -charged, other))
        for key, value in {
            "load_mwh": load,
            "renewable_available_mwh": available,
            "renewable_firm_mwh": firm,
            "renewable_produced_mwh": renewable,
            "storage_charged_mwh": charged,
            "storage_discharged_mwh": discharged,
            "other_injection_mwh": other,
            "pcc_signed_mwh": received,
            "network_losses_mwh": losses,
        }.items():
            energy.setdefault(key, []).append(value)
        if (minute + 1) % (15 if replay is not None else 120) == 0:
            print(f"Metered {minute + 1}/{replay_minutes} minutes", flush=True)
    completed = len(charges)
    result = {
        "scope": "native_second_installed_purchase_closed_loop"
        if args.installed_renewable_feedback
        else "native_second_finite_backup_closed_loop"
        if replay
        else "native_second_archived_renewable_point_metering"
        if verified_day is not None
        else "native_second_physical_points",
        "plan_sha256": sha256(raw).hexdigest(),
        "case_sha256": sha256(frozen).hexdigest(),
        "request_sha256": sha256(submission_raw).hexdigest(),
        "code_sha256": code_hash,
        "experiment_sha256": experiment_hash,
        **({"replayed_prefix_minutes": restored, "prefix_sha256": digest} if restored else {}),
        "point_bill": execution_bill(minutes, completed, charges).model_dump(
            mode="json"
        ),
        "network": monitor.result(
            minutes, completed, stop, certification_performed=replay is not None
        ).model_dump(mode="json"),
        "lines": line_meter.result().model_dump(mode="json"),
        "root_receiving_export_minutes": line_meter.export_minutes,
        "energy_balance_mwh": {key: fsum(values) for key, values in energy.items()},
        "energy_balance_slots_mwh": [
            {
                key: fsum(values[start : start + study.step_minutes])
                for key, values in energy.items()
            }
            for start in range(0, completed, study.step_minutes)
        ],
        "capability_interventions": clipped_samples,
        **({"selected_native_intervals": interval_audit} if interval_audit else {}),
        "terminal_storage_mwh": state.storage_energy_mwh,
        **(
            {
                "held_renewable_command_audit": {
                    "minutes_with_corrections": len(held_audits),
                    "commands": sum(row.commands for row in held_audits),
                    "command_intervals": sum(row.seconds for row in held_audits),
                    "maximum_p_error_mw": max(
                        (row.maximum_p_error_mw for row in held_audits), default=0.0
                    ),
                    "maximum_q_error_mvar": max(
                        (row.maximum_q_error_mvar for row in held_audits), default=0.0
                    ),
                    "checked_packet_terminal_states": len(held_packet_terminal_audits),
                    "nonidentical_packet_terminal_states": sum(
                        row.maximum_endpoint_p_error_mw != 0.0
                        or row.maximum_endpoint_q_error_mvar != 0.0
                        for row in held_packet_terminal_audits
                    ),
                    "maximum_packet_terminal_p_error_mw": max(
                        (
                            row.maximum_endpoint_p_error_mw
                            for row in held_packet_terminal_audits
                        ),
                        default=0.0,
                    ),
                    "maximum_packet_terminal_q_error_mvar": max(
                        (
                            row.maximum_endpoint_q_error_mvar
                            for row in held_packet_terminal_audits
                        ),
                        default=0.0,
                    ),
                }
            }
            if args.audit_held_renewable_commands
            else {}
        ),
        **(
            {
                "verified_renewable_replay": {
                    "report_sha256": verified_day.replay_sha256,
                    "certified_day_intervals": verified_day.minute_count * 60,
                    "metered_prefix_minutes": completed,
                    "paired_metered_minutes": completed
                    - completed % verified_day.packet_minutes,
                    "receiving_lower_mw": verified_day.receiving_lower_mw,
                    "paired_savings_mwh": fsum(
                        row.point_purchase_reduction_mwh
                        for row in verified_day.packets[
                            : completed // verified_day.packet_minutes
                        ]
                    ),
                }
            }
            if verified_day is not None
            else {}
        ),
        **(
            {
                "native_continuation": {
                    "archive": replay.archive.manifest(),
                    "replay_domain_sha256": replay.domain_sha256,
                    "attempted_prefix_minutes": replay_minutes,
                    "certified_intervals": native_intervals,
                    "changed_command_minutes": commanded_differently,
                    **(
                        {
                            "adopted_renewable_packets": adopted_packets,
                            "adopted_renewable_revisions": adopted_revisions,
                            "retained_renewable_revisions": retained_revisions,
                            "renewable_planning_receiving_margin_mw": replay.renewable.receiving_margin_mw,
                        }
                        if replay.renewable is not None
                        else {}
                    ),
                    "last_actual_state": replay.controller.state.model_dump(
                        mode="json"
                    ),
                    "receiving_lower_mw": {
                        key: min(values) if values else None
                        for key, values in continuous_receiving.items()
                    },
                    "receiving_unproven_minutes": {
                        key: sum(value < 0 for value in values)
                        for key, values in continuous_receiving.items()
                    },
                }
            }
            if replay
            else {}
        ),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"Point replay evidence saved to {args.output}", flush=True)


if __name__ == "__main__":
    main()
