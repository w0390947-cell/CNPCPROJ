"""Screen renewable corrections between fixed states on a frozen single-grid case."""

import argparse
import json
from dataclasses import asdict, dataclass
from fractions import Fraction
from functools import reduce
from hashlib import sha256
from inspect import getfile
from math import fsum, isfinite
from pathlib import Path
from time import perf_counter
from typing import TypeAlias, TypedDict

from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.single_fleet_execution import display_forecast
from oilfield_energy.bootstrap.adapters.single_fleet_input import (
    prepare_interval_profile,
)
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    certify_ac_box,
    certify_affine_ac_path,
    certify_sampled_ac_window,
    radial_point_observation,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACPointObservation,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.api import (
    propagate_device_command,
    sample_device_path,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
)
from oilfield_energy.modules.studies.api import (
    captured_load_observation_bounds,
    captured_renewable_observation_bounds,
    generate_external_cycle,
)
from oilfield_energy.modules.studies.contracts import ExternalCycle, SecondInputPolicy
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import (
    PublishedProfileAxes,
    RenewableForecastAdmission,
    device_model_at,
)
from oilfield_energy.workflows.single_execution.contracts import (
    ForecastAdmissionProof,
    PowerRows,
    PublishedMinuteBounds,
    UnifiedDomain,
)

from .fast_renewable_return import RenewableCorrection, select_renewable_correction
from .replay_single_linear import downstream_buses
from .segmented_renewable_return import (
    LossCapLimit,
    SegmentedRenewableCorrection,
    select_segmented_renewable_correction,
)

ReplayMinute: TypeAlias = tuple[MultiDevicePathTrace, ExternalCycle]
LowerRows: TypeAlias = tuple[tuple[float, ...], ...]
IntervalAxis: TypeAlias = tuple[PowerInterval, ...]
IntervalPoint: TypeAlias = tuple[IntervalAxis, IntervalAxis]


class MinuteEvidence(TypedDict):
    certified_intervals: int
    native_ac_requests: int
    receiving_lower_mw: dict[int, float]
    point_purchase_reduction_mwh: float
    reference_purchase_mwh: float
    corrected_purchase_mwh: float


@dataclass(frozen=True)
class VerifiedNativeMinute:
    evidence: MinuteEvidence
    reference_points: list[tuple[ACPointObservation, float]]
    corrected_points: list[tuple[ACPointObservation, float]]


@dataclass(frozen=True)
class PendingMinute:
    replay: ReplayMinute
    availability: LowerRows
    demand: LowerRows
    reactive: LowerRows | None
    forecast_seconds: float


@dataclass(frozen=True)
class PacketDecision:
    second: int
    availability: LowerRows
    demand: LowerRows
    forecast_seconds: float
    observed_loads: tuple[PublishedMinuteBounds, ...] | None = None


def _join_bounds(first: LowerRows, second: LowerRows) -> LowerRows:
    """Use the stricter bound at either side of the shared minute boundary."""
    boundary = tuple(min(a, b) for a, b in zip(first[-1], second[0], strict=True))
    return (*first[:-1], boundary, *second[1:])


def _strengthen_bounds(earlier: LowerRows, latest: LowerRows) -> LowerRows:
    """Intersect the previous forecast with a newly available bound for its suffix."""
    cut = len(earlier) - len(latest)
    return (
        *earlier[:cut],
        *(
            tuple(max(a, b) for a, b in zip(left, right, strict=True))
            for left, right in zip(earlier[cut:], latest, strict=True)
        ),
    )


def _observation_bounds(
    cycle: ExternalCycle,
    model: MultiDeviceModel,
    load_baseline_mw: tuple[float, ...],
    renewable_baseline_mw: dict[str, float],
    start: int,
    policy: SecondInputPolicy,
    observed_at: int | None,
    *,
    prior_second: int = 0,
) -> tuple[LowerRows, PowerRows]:
    visible = None if observed_at is None else cycle.samples[observed_at]
    opening = None if observed_at is None else cycle.samples[prior_second]
    capture_at = 0 if observed_at is None else observed_at
    stop = start + capture_at
    duration = 60 - capture_at
    load_axes = tuple(
        captured_load_observation_bounds(
            None if visible is None else visible.load_p_mw[i],
            baseline,
            stop,
            duration,
            policy,
            previous_observation=None
            if opening is None
            else (start + prior_second, opening.load_p_mw[i]),
        )
        for i, baseline in enumerate(load_baseline_mw)
    )
    renewable_axes = tuple(
        tuple(
            band.low
            for band in captured_renewable_observation_bounds(
                None if visible is None else visible.available_mw[i],
                renewable_baseline_mw[resource.resource_id],
                resource.p.high,
                stop,
                duration,
                policy,
                previous_observation=None
                if opening is None
                else (start + prior_second, opening.available_mw[i]),
            )
        )
        if resource.kind in ("wind", "pv")
        else (0.0,) * (duration + 1)
        for i, resource in enumerate(model.resources)
    )
    return tuple(zip(*renewable_axes, strict=True)), tuple(zip(*load_axes, strict=True))


def _lower_loads(rows: PowerRows) -> LowerRows:
    return tuple(tuple(bound.low for bound in row) for row in rows)


def _verify(
    network: RadialEnvelope,
    model: MultiDeviceModel,
    trace: MultiDevicePathTrace,
    external: ExternalCycle,
    axes: tuple[int, ...],
    additions_mw: tuple[tuple[float, ...], ...],
    *,
    use_certified_losses: bool,
    ac_group_seconds: int,
) -> VerifiedNativeMinute:
    coordinates = tuple(network.buses.index(device.bus) for device in model.resources)
    roots = {
        i: buses
        for i, buses in enumerate(downstream_buses(network))
        if network.branches[i].parent == network.slack
    }
    minima: dict[int, Fraction] = {}
    reference_points: list[tuple[ACPointObservation, float]] = []
    corrected_points: list[tuple[ACPointObservation, float]] = []
    renewables = tuple(
        i for i, device in enumerate(model.resources) if device.kind in ("wind", "pv")
    )
    hours = external.policy.step_seconds / 3600

    def nodal(
        loads: tuple[float, ...], injections: tuple[float, ...]
    ) -> tuple[Fraction, ...]:
        net = list(map(Fraction, loads))
        for bus, value in zip(coordinates, injections, strict=True):
            net[bus] -= Fraction(value)
        return tuple(net)

    def box(net: tuple[Fraction, ...]) -> tuple[PowerInterval, ...]:
        return tuple(
            PowerInterval(low=lower(value), high=upper(value)) for value in net
        )

    def accumulate_receiving(
        first: tuple[PowerInterval, ...],
        last: tuple[PowerInterval, ...],
        currents: tuple[PowerInterval, ...],
    ) -> None:
        bounds = receiving_active_lower_bounds(network, first, last, currents)
        for branch in roots:
            bound = Fraction(bounds[branch])
            minima[branch] = min(minima.get(branch, bound), bound)

    rows: list[tuple[tuple[Fraction, ...], tuple[Fraction, ...]]] = []
    end_active: tuple[float, ...] = ()
    clock = len(trace.samples) - 1
    for second, (path, observed, additions) in enumerate(
        zip(trace.samples, external.samples, additions_mw, strict=True)
    ):
        if any(
            not 0 <= path.state.p_mw[i] <= observed.available_mw[i] for i in renewables
        ):
            raise ValueError(
                "retained renewable trajectory exceeds observed availability"
            )
        active = list(path.state.p_mw)
        for i, addition in zip(axes, additions, strict=True):
            if addition != 0:
                active[i] += addition
                if not 0 <= active[i] <= observed.available_mw[i]:
                    raise ValueError(
                        "corrected renewable trajectory exceeds observed availability"
                    )
        net_p = nodal(observed.load_p_mw, tuple(active))
        net_q = nodal(observed.load_q_mvar, path.state.q_mvar)
        rows.append((net_p, net_q))
        if second == clock:
            end_active = tuple(active)
        else:
            baseline_net = nodal(observed.load_p_mw, path.state.p_mw)
            original = radial_point_observation(
                network,
                tuple(map(float, baseline_net)),
                tuple(map(float, net_q)),
                branch_powers=True,
            )
            proposed = radial_point_observation(
                network,
                tuple(map(float, net_p)),
                tuple(map(float, net_q)),
                branch_powers=True,
            )
            reference_points.append((original, hours))
            corrected_points.append((proposed, hours))
    paths = [*rows]
    if external.closing_load is not None:
        tail = trace.samples[-1].state
        paths[-1] = (
            nodal(external.closing_load.load_p_mw, end_active),
            nodal(external.closing_load.load_q_mvar, tail.q_mvar),
        )
        incoming_p = box(rows[-1][0])
        incoming = certify_ac_box(network, incoming_p, box(rows[-1][1]))
        if not incoming.certified:
            raise ValueError(
                f"AC path rejected the incoming load boundary: {incoming.reason}"
            )
        if use_certified_losses:
            accumulate_receiving(
                incoming_p, incoming_p, incoming.branch_current_pu_bounds
            )
    points: tuple[IntervalPoint, ...] = tuple((box(p), box(q)) for p, q in paths)
    requests = int(external.closing_load is not None)
    zero = PowerInterval(low=0.0, high=0.0)
    zero_axis = (zero,) * len(network.buses)

    def certify_group(start: int, stop: int) -> None:
        nonlocal requests
        requests += 1
        if stop - start == 1:
            left, right = points[start], points[stop]
            proof = certify_affine_ac_path(network, *left, *right, maximum_bisections=3)
            if not proof.certified:
                raise ValueError(
                    f"native AC path rejected the correction: {proof.reason}"
                )
            if use_certified_losses:
                accumulate_receiving(left[0], right[0], proof.branch_current_pu_bounds)
            return

        window_p, window_q = zip(*points[start : stop + 1], strict=True)
        enclosure = certify_sampled_ac_window(network, window_p, window_q)
        if enclosure.certified:
            if not use_certified_losses:
                return
            losses = receiving_active_lower_bounds(
                network, zero_axis, zero_axis, enclosure.branch_current_pu_bounds
            )
            bounds = {
                branch: Fraction(losses[branch])
                + min(
                    sum((Fraction(p[bus].low) for bus in buses), Fraction(0))
                    for p in window_p
                )
                for branch, buses in roots.items()
            }
            if all(bound >= 0 for bound in bounds.values()):
                for branch, bound in bounds.items():
                    minima[branch] = min(minima.get(branch, bound), bound)
                return
        middle = (start + stop) // 2
        certify_group(start, middle)
        certify_group(middle, stop)

    for start in range(0, clock, ac_group_seconds):
        certify_group(start, min(start + ac_group_seconds, clock))
    if not use_certified_losses:
        for branch, buses in roots.items():
            minima[branch] = min(
                sum((load[b] for b in buses), Fraction(0))
                for load, _ in (*paths, rows[-1])
            )
    if any(bound < 0 for bound in minima.values()):
        raise ValueError("continuous receiving direction is unproven for a root feeder")
    reference_mwh = fsum(
        max(0.0, point.pcc_p_mw) * hours for point, hours in reference_points
    )
    corrected_mwh = fsum(
        max(0.0, point.pcc_p_mw) * hours for point, hours in corrected_points
    )
    return VerifiedNativeMinute(
        {
            "certified_intervals": clock,
            "native_ac_requests": requests,
            "receiving_lower_mw": {i: lower(v) for i, v in minima.items()},
            "point_purchase_reduction_mwh": reference_mwh - corrected_mwh,
            "reference_purchase_mwh": reference_mwh,
            "corrected_purchase_mwh": corrected_mwh,
        },
        reference_points,
        corrected_points,
    )


def _replay_candidate(
    network: RadialEnvelope,
    model: MultiDeviceModel,
    packet: tuple[ReplayMinute, ...],
    proposal: RenewableCorrection | SegmentedRenewableCorrection | None,
    *,
    minute: int,
    observed_at: int,
    peak_at: int,
    use_certified_losses: bool,
    ac_group_seconds: int,
    line_meters: tuple[DailyLineMeter, DailyLineMeter],
) -> dict[str, object]:
    row: dict[str, object] = {
        "minute": minute,
        "estimated_reduction_mwh": 0.0
        if proposal is None
        else proposal.left_sample_energy_mwh,
    }
    controls: dict[str, object]
    if proposal is None:
        additions = ((),) * (len(packet) * 60 + 1)
        controls = {}
    elif isinstance(proposal, SegmentedRenewableCorrection):
        additions = proposal.sample_additions()
        controls = {
            "seconds": proposal.seconds,
            "additions_at_knots_mw": proposal.additions_at_knots_mw,
            "commands": [
                command.model_dump(mode="json") for command in proposal.commands
            ],
        }
    else:
        weights = tuple(
            max(
                0,
                min(
                    (t - observed_at) / (peak_at - observed_at),
                    (60 - t) / (60 - peak_at),
                ),
            )
            for t in range(61)
        )
        additions = tuple(
            tuple(w * p for p in proposal.peak_addition_mw) for w in weights
        )
        row["peak_second"] = peak_at
        controls = {
            "peak_addition_mw": proposal.peak_addition_mw,
            "rise_command": proposal.rise_command.model_dump(mode="json"),
            "return_command": proposal.return_command.model_dump(mode="json"),
        }
    try:
        observations = tuple(
            _verify(
                network,
                model,
                reference,
                cycle,
                () if proposal is None else proposal.axes,
                additions[k * 60 : (k + 1) * 60 + 1],
                use_certified_losses=use_certified_losses,
                ac_group_seconds=ac_group_seconds,
            )
            for k, (reference, cycle) in enumerate(packet)
        )
        checks = tuple(item.evidence for item in observations)
        for k, item in enumerate(observations):
            line_meters[0].record(minute + k, item.reference_points)
            line_meters[1].record(minute + k, item.corrected_points)
        row.update(
            {
                "certified_intervals": sum(
                    item["certified_intervals"] for item in checks
                ),
                "native_ac_requests": sum(
                    item["native_ac_requests"] for item in checks
                ),
                "receiving_lower_mw": {
                    branch: min(item["receiving_lower_mw"][branch] for item in checks)
                    for branch in checks[0]["receiving_lower_mw"]
                },
                "point_purchase_reduction_mwh": fsum(
                    item["point_purchase_reduction_mwh"] for item in checks
                ),
                "reference_purchase_mwh": fsum(
                    item["reference_purchase_mwh"] for item in checks
                ),
                "corrected_purchase_mwh": fsum(
                    item["corrected_purchase_mwh"] for item in checks
                ),
            }
        )
        row["correction"] = (
            None
            if proposal is None
            else {
                "resource_ids": [model.resources[i].resource_id for i in proposal.axes],
                **controls,
            }
        )
    except ValueError as error:
        row["failure"] = str(error)
    return row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--window", type=int, nargs=2, action="append", required=True)
    verification = parser.add_mutually_exclusive_group()
    verification.add_argument("--verify-top", type=int, default=3)
    verification.add_argument(
        "--verify-all",
        action="store_true",
        help="independently replay every requested minute",
    )
    parser.add_argument(
        "--verify-rating-command",
        action="store_true",
        help="replay the research variant that limits commands by the equipment rating",
    )
    parser.add_argument("--observation-second", type=int, default=5)
    parser.add_argument(
        "--initial-feedback-delay-seconds",
        type=int,
        default=0,
        help="hold the retained path between the first observation and first command",
    )
    parser.add_argument(
        "--plan-before-observation",
        action="store_true",
        help="prepare a forecast-only correction at the packet opening, then refresh it",
    )
    parser.add_argument(
        "--receiving-margin-mw",
        type=float,
        default=0.004,
        help="positive forecast import reserve at each feeder receiving end",
    )
    shape = parser.add_mutually_exclusive_group()
    shape.add_argument("--peak-second", type=int, action="append")
    shape.add_argument(
        "--knots", type=int, nargs="+", help="optimize powers at these interior seconds"
    )
    packet_size = parser.add_mutually_exclusive_group()
    packet_size.add_argument(
        "--pair-minutes",
        dest="packet_minutes",
        action="store_const",
        const=2,
        help="restore every second minute using a knot at the shared boundary",
    )
    packet_size.add_argument(
        "--packet-minutes",
        type=int,
        choices=(1, 2, 3),
        help="minutes between restorations of the retained operating state",
    )
    parser.set_defaults(packet_minutes=1)
    parser.add_argument(
        "--refresh-at",
        type=int,
        nargs="+",
        default=(),
        help="replan at these existing knots using two observations and the held prefix",
    )
    parser.add_argument(
        "--feedback-delay-seconds",
        type=int,
        default=0,
        help="the newest refresh observation precedes the command knot by this many seconds",
    )
    parser.add_argument(
        "--enforce-feedback-deadline",
        action="store_true",
        help="retain the accepted path if forecast preparation and feedback exceed the delay",
    )
    parser.add_argument(
        "--certify-forecast-before-adoption",
        action="store_true",
        help="include a forecast AC suffix proof in each two-minute feedback deadline",
    )
    parser.add_argument(
        "--allow-redistribution",
        action="store_true",
        help="allow reductions at some segmented renewable points to improve net energy",
    )
    parser.add_argument(
        "--use-downstream-loss-bounds",
        action="store_true",
        help="credit guaranteed downstream series losses and verify the line terminals in AC",
    )
    parser.add_argument(
        "--loss-cap-limit",
        choices=("rating", "forecast"),
        default="rating",
        help="renewable upper bounds used for the downstream loss floor",
    )
    parser.add_argument(
        "--ac-group-seconds",
        type=int,
        default=1,
        help="largest continuous AC group in the independent native replay",
    )
    args = parser.parse_args()
    windows: list[list[int]] = args.window
    first_observation: int = args.observation_second
    initial_delay: int = args.initial_feedback_delay_seconds
    initial_command_second = first_observation + initial_delay
    preplan: bool = args.plan_before_observation
    planned_at = 0 if preplan else initial_command_second
    deadline_by_stage = {planned_at: 0, initial_command_second: initial_delay}
    peak_choices: tuple[int, ...] = (
        tuple(args.peak_second) if args.peak_second else (30,)
    )
    packet_minutes: int = args.packet_minutes
    duration = 60 * packet_minutes
    seconds = (
        ((0, initial_command_second) if preplan else (initial_command_second,))
        + (*args.knots, duration)
        if args.knots
        else ()
    )
    refresh_seconds: tuple[int, ...] = tuple(args.refresh_at)
    record_feedback = bool(refresh_seconds or initial_delay)
    feedback_delay: int = args.feedback_delay_seconds
    enforce_deadline: bool = args.enforce_feedback_deadline
    forecast_admission: bool = args.certify_forecast_before_adoption
    if forecast_admission and not (
        seconds and preplan and packet_minutes == 2 and enforce_deadline
    ):
        parser.error(
            "forecast admission requires two-minute preplans and enforced deadlines"
        )
    if initial_delay < 0 or (initial_delay and not seconds):
        parser.error("an initial feedback delay requires a segmented trajectory")
    if preplan and not initial_delay:
        parser.error(
            "preplanning requires a positive delay for the first observed feedback"
        )
    if any(t not in seconds[1:-1] for t in refresh_seconds) or (
        tuple(sorted(set(refresh_seconds))) != refresh_seconds
    ):
        parser.error(
            "refresh times must be increasing interior knots of the retained packet"
        )
    if enforce_deadline and (
        (not initial_delay and feedback_delay <= 0)
        or (refresh_seconds and feedback_delay <= 0)
    ):
        parser.error("each feedback stage with a deadline needs a positive delay")
    if (
        feedback_delay < 0
        or (feedback_delay and not refresh_seconds)
        or any(
            t - feedback_delay <= initial_command_second
            or (t - feedback_delay) % 60 == 0
            for t in refresh_seconds
        )
    ):
        parser.error(
            "each refresh needs two observations in the same minute after the first plan"
        )
    if any(t not in seconds for t in range(60, duration, 60)) or any(
        a % packet_minutes or b % packet_minutes for a, b in windows
    ):
        parser.error(
            "corrections require knots at shared minutes and windows aligned to the packet length"
        )
    if args.allow_redistribution and not seconds:
        parser.error("redistribution requires a segmented trajectory")
    if args.use_downstream_loss_bounds and not seconds:
        parser.error("downstream loss bounds require a segmented trajectory")
    loss_cap_limit: LossCapLimit = args.loss_cap_limit
    if loss_cap_limit == "forecast" and not args.use_downstream_loss_bounds:
        parser.error("forecast loss caps require downstream loss bounds")
    margin: float = args.receiving_margin_mw
    if not isfinite(margin) or margin <= 0:
        parser.error("the forecast receiving margin must be positive and finite")
    if not 1 <= args.ac_group_seconds <= 60:
        parser.error("AC group width must lie between one second and one minute")
    if (
        not 0 < first_observation <= initial_command_second < 60
        or not all(
            initial_command_second < peak < duration
            for peak in (args.knots or peak_choices)
        )
        or any(a >= b for a, b in zip(seconds[:-1], seconds[1:], strict=True))
    ):
        parser.error(
            "the second observation and each interior time must precede the minute boundary"
        )
    started = perf_counter()
    code_hash = source_digest()
    model_hash = sha256(
        Path(__file__).with_name("fast_renewable_return.py").read_bytes()
    ).hexdigest()
    probe_hash = sha256(Path(__file__).read_bytes()).hexdigest()
    segmented_hash = (
        sha256(
            Path(__file__).with_name("segmented_renewable_return.py").read_bytes()
        ).hexdigest()
        if seconds
        else None
    )
    forecast_hashes = (
        {
            key: sha256(Path(getfile(implementation)).read_bytes()).hexdigest()
            for key, implementation in (
                ("forecast_admission_sha256", RenewableForecastAdmission),
                ("forecast_bounds_sha256", PublishedProfileAxes),
            )
        }
        if forecast_admission
        else {}
    )
    plan_raw = args.plan.read_bytes()
    case_raw = (args.matched_case / "case.json").read_bytes()
    request_raw = (args.matched_case / "submission.json").read_bytes()
    case = NetworkResearchCase.model_validate_json(case_raw)
    request = json.loads(request_raw)
    data = json.loads(plan_raw)
    domain = UnifiedDomain.model_validate(data["domain"])
    study = case.fleet_profile
    backup = domain.finite_backup
    model = domain.devices
    if (
        study is None
        or backup is None
        or not isinstance(model, MultiDeviceModel)
        or len(case.network.regions) != 1
        or study.curve_interpolation != "hold"
        or case.execution_events
        or case.device_command_events
        or data["frozen_revision"] != request["expected_revision"]
        or any(not 0 <= start < stop <= len(backup.commands) for start, stop in windows)
        or args.verify_top < 0
    ):
        parser.error(
            "this experiment needs matching held windows without exogenous events"
        )
    region = case.network.regions[0]
    events = profile_energy_events(study, region.id, case.storage_energy_events)
    profile = FleetProfile(
        study, region, request["expected_revision"], None, (), events
    )
    _, ports, identity = prepare_interval_profile(study, region, energy_events=events)
    network = domain.network
    if ports.domain.network != network:
        parser.error("the original network differs from the supplied plan")
    line_meters = (
        DailyLineMeter(
            study.daily_power_factor_lines,
            network,
            identity.branch_ids,
            study.start,
            len(backup.commands),
        ),
        DailyLineMeter(
            study.daily_power_factor_lines,
            network,
            identity.branch_ids,
            study.start,
            len(backup.commands),
        ),
    )
    published = display_forecast(profile, network.buses)
    available = {row.id: row.available_mw for row in ports.inputs.renewables}
    load = {row.bus_id: row.values for row in published.load_p}
    load_q = {row.bus_id: row.values for row in published.load_q}
    policy = SecondInputPolicy(
        step_seconds=request["request"]["sample_step_seconds"],
        **request["request"]["disturbance"],
    )
    if policy.step_seconds != 1:
        parser.error("fast correction screening uses the original one-second inputs")
    origin = (
        published.start.hour * 3600
        + published.start.minute * 60
        + published.start.second
    )
    published_axes = PublishedProfileAxes(
        tuple(load[bus] for bus in network.buses),
        tuple(load_q[bus] for bus in network.buses),
        available,
        origin,
        study.step_minutes,
    )
    wanted = {n for start, stop in windows for n in range(start, stop)}
    state = MultiDeviceState.model_validate(data["initial"])
    records: list[dict[str, object]] = []
    verified: list[dict[str, object]] = []
    candidates: list[
        tuple[
            float,
            int,
            int,
            RenewableCorrection | SegmentedRenewableCorrection,
            tuple[ReplayMinute, ...],
        ]
    ] = []
    pending = list[PendingMinute]()
    first_observed_bounds: tuple[LowerRows, LowerRows, PowerRows, float] | None = None
    for minute, command in enumerate(backup.commands[: max(wanted) + 1]):
        minute_model = device_model_at(domain, minute)
        previous = state
        propagated = propagate_device_command(minute_model, state, command)
        if not isinstance(propagated, MultiDeviceState):
            raise ValueError("the retained plan lost its energy identities")
        state = propagated
        if minute not in wanted:
            continue
        reference = sample_device_path(minute_model, previous, command, step_seconds=1)
        if not isinstance(reference, MultiDevicePathTrace):
            raise ValueError("the retained plan lacks per-device samples")
        cycle = generate_external_cycle(
            published,
            model,
            network.buses,
            minute,
            policy=policy,
            availability_by_id=available,
            hold_baseline=True,
            record_closing_load=True,
        )
        position = minute % packet_minutes
        initial_forecast_started = perf_counter()
        start = origin + minute * 60
        slot = minute // study.step_minutes
        load_baseline = tuple(load[bus][slot] for bus in network.buses)
        renewable_baseline = {
            resource_id: row[slot] for resource_id, row in available.items()
        }
        available_rows, active_bounds = _observation_bounds(
            cycle,
            model,
            load_baseline,
            renewable_baseline,
            start,
            policy,
            None if position else first_observation,
        )
        load_rows = _lower_loads(active_bounds)
        if not position:
            available_rows = available_rows[initial_delay:]
            load_rows = load_rows[initial_delay:]
            if preplan:
                first_observed_bounds = (
                    available_rows,
                    load_rows,
                    active_bounds,
                    perf_counter() - initial_forecast_started,
                )
                initial_forecast_started = perf_counter()
                available_rows, active_bounds = _observation_bounds(
                    cycle, model, load_baseline, renewable_baseline, start, policy, None
                )
                load_rows = _lower_loads(active_bounds)
        q_rows: LowerRows | None = None
        if args.use_downstream_loss_bounds:
            q_floor: list[float] = []
            for bus in network.buses:
                baseline_q = load_q[bus][slot]
                band = captured_load_observation_bounds(
                    None, abs(baseline_q), start, 0, policy
                )[0]
                q_floor.append(band.low if baseline_q >= 0 else -band.high)
            q_rows = (tuple(q_floor),) * len(load_rows)
        if len(pending) != position:
            raise ValueError("packet does not contain consecutive minutes")
        if (
            pending
            and pending[-1].replay[0].samples[-1].state != reference.samples[0].state
        ):
            raise ValueError("retained state differs at the shared minute boundary")
        pending.append(
            PendingMinute(
                (reference, cycle),
                available_rows,
                load_rows,
                q_rows,
                perf_counter() - initial_forecast_started,
            )
        )
        if position + 1 < packet_minutes:
            continue
        packet: tuple[ReplayMinute, ...] = tuple(item.replay for item in pending)
        available_by_minute = [item.availability for item in pending]
        load_by_minute = [item.demand for item in pending]
        initial_forecast_seconds = pending[0].forecast_seconds
        available_rows = reduce(_join_bounds, available_by_minute)
        load_rows = reduce(_join_bounds, load_by_minute)
        q_rows = (
            reduce(
                _join_bounds,
                (item.reactive for item in pending if item.reactive is not None),
            )
            if args.use_downstream_loss_bounds
            else None
        )
        pending.clear()
        segmented_reference: MultiDevicePathTrace | tuple[MultiDeviceState, ...] = (
            reference
            if packet_minutes == 1
            else (
                *(sample.state for trace, _ in packet for sample in trace.samples[:-1]),
                reference.samples[-1].state,
            )
        )
        record_minute = minute + 1 - packet_minutes
        admission: RenewableForecastAdmission | None = None
        retained_proof: ForecastAdmissionProof | None = None
        guarded_bounds: list[PublishedMinuteBounds] = []
        if forecast_admission:
            assert isinstance(segmented_reference, tuple)
            published_bounds = tuple(
                published_axes.minute(i, model, policy)
                for i in range(record_minute, record_minute + 3)
            )
            admission = RenewableForecastAdmission(
                network, model, (packet[0][0], packet[1][0]), published_bounds, clock=perf_counter
            )
            guarded_bounds = list(published_bounds)
            try:
                retained_proof = admission.certify(None, 0, available_rows, None)
            except ValueError as error:
                raise ValueError(
                    f"retained forecast not certified at minute {record_minute}: {error}"
                ) from error

        def tighten_admission_loads(
            packet_index: int,
            observed: int,
            prior: int,
            active: PowerRows,
        ) -> tuple[PublishedMinuteBounds, ...] | None:
            if admission is None:
                return None
            samples = packet[packet_index][1].samples
            active, reactive = published_axes.observed_loads(
                record_minute + packet_index,
                observed,
                samples[observed],
                prior,
                samples[prior],
                policy,
                active_bounds=active,
            )
            existing = guarded_bounds[packet_index]
            guarded_bounds[packet_index] = existing.tighten_loads(
                observed, active, reactive
            )
            return tuple(guarded_bounds)

        revisions: list[PacketDecision] = []
        if first_observed_bounds is not None:
            measured_available, measured_load, measured_active, forecast_elapsed = (
                first_observed_bounds
            )
            forecast_started = perf_counter()
            available_by_minute[0] = _strengthen_bounds(
                available_by_minute[0], measured_available
            )
            load_by_minute[0] = _strengthen_bounds(load_by_minute[0], measured_load)
            revised_available = reduce(_join_bounds, available_by_minute)
            revised_load = reduce(_join_bounds, load_by_minute)
            observed_loads = tighten_admission_loads(
                0, first_observation, 0, measured_active
            )
            revisions.append(
                PacketDecision(
                    initial_command_second,
                    revised_available,
                    revised_load,
                    forecast_elapsed + (perf_counter() - forecast_started),
                    observed_loads,
                )
            )
            first_observed_bounds = None
        for refresh in refresh_seconds:
            forecast_started = perf_counter()
            packet_index, second = divmod(refresh - feedback_delay, 60)
            observed_minute = record_minute + packet_index
            observed_slot = observed_minute // study.step_minutes
            measured_available, measured_active = _observation_bounds(
                packet[packet_index][1],
                model,
                tuple(load[bus][observed_slot] for bus in network.buses),
                {
                    resource: values[observed_slot]
                    for resource, values in available.items()
                },
                origin + observed_minute * 60,
                policy,
                second,
                prior_second=second - 1,
            )
            measured_load = _lower_loads(measured_active)
            available_by_minute[packet_index] = _strengthen_bounds(
                available_by_minute[packet_index], measured_available
            )
            load_by_minute[packet_index] = _strengthen_bounds(
                load_by_minute[packet_index], measured_load
            )
            revised_available = reduce(_join_bounds, available_by_minute)
            revised_load = reduce(_join_bounds, load_by_minute)
            observed_loads = tighten_admission_loads(
                packet_index, second, second - 1, measured_active
            )
            revisions.append(
                PacketDecision(
                    refresh,
                    revised_available,
                    revised_load,
                    perf_counter() - forecast_started,
                    observed_loads,
                )
            )
        record: dict[str, object] = {"minute": record_minute}
        if retained_proof is not None:
            record["retained_forecast_ac"] = asdict(retained_proof)
        records.append(record)
        for firm_limit in (True, False):
            key = "firm_command" if firm_limit else "nameplate_command"
            options: list[
                tuple[int, RenewableCorrection | SegmentedRenewableCorrection]
            ] = []
            failures: dict[int, str] = {}
            adopted: list[int] = []
            decision_seconds: dict[int, float] = {}
            feedback_seconds: dict[int, float] = {}
            forecast_ac_proofs: dict[int, dict[str, object]] = {}
            for peak_at in (0,) if seconds else peak_choices:
                if seconds:
                    incumbent: SegmentedRenewableCorrection | None = None
                    for stage in (
                        PacketDecision(
                            planned_at,
                            available_rows,
                            load_rows,
                            initial_forecast_seconds,
                        ),
                        *revisions,
                    ):
                        decision = stage.second
                        forecast_seconds = stage.forecast_seconds
                        decision_started = perf_counter()
                        deadline = deadline_by_stage.get(decision, feedback_delay)
                        proof: ForecastAdmissionProof | None = None
                        try:
                            revised = select_segmented_renewable_correction(
                                network,
                                model,
                                segmented_reference,
                                stage.availability,
                                stage.demand,
                                seconds=seconds,
                                receiving_margin_mw=margin,
                                use_firm_command_limit=firm_limit,
                                allow_redistribution=bool(args.allow_redistribution),
                                replan_second=decision,
                                incumbent=incumbent,
                                load_q_lower_mvar=q_rows,
                                loss_cap_limit=loss_cap_limit,
                                certify_enclosure=admission is None,
                            )
                            if (
                                admission is not None
                                and revised is not None
                                and revised is not incumbent
                            ):
                                deadline_at = (
                                    decision_started + deadline - forecast_seconds
                                    if deadline
                                    else None
                                )
                                proof = admission.certify(
                                    revised.hold_schedule(model),
                                    decision,
                                    stage.availability,
                                    deadline_at,
                                    stage.observed_loads,
                                    retained=None if incumbent is None else incumbent.hold_schedule(model),
                                )
                        except ValueError as error:
                            failures[decision] = str(error)
                            continue
                        finally:
                            decision_seconds[decision] = (
                                perf_counter() - decision_started
                            )
                            if initial_delay or decision != initial_command_second:
                                feedback_seconds[decision] = (
                                    forecast_seconds + decision_seconds[decision]
                                )
                        if (
                            enforce_deadline
                            and deadline
                            and feedback_seconds[decision] > deadline
                        ):
                            failures[decision] = (
                                "measured feedback exceeded the command deadline"
                            )
                            continue
                        if revised is not None and revised is not incumbent:
                            if proof is not None:
                                forecast_ac_proofs[decision] = asdict(proof)
                            adopted.append(decision)
                            incumbent = revised
                    proposal = incumbent
                else:
                    try:
                        proposal = select_renewable_correction(
                            network,
                            model,
                            reference,
                            available_rows,
                            load_rows,
                            observe_second=initial_command_second,
                            peak_second=peak_at,
                            receiving_margin_mw=margin,
                            use_firm_command_limit=firm_limit,
                        )
                    except ValueError as error:
                        failures[peak_at] = str(error)
                        continue
                if proposal is not None:
                    options.append((peak_at, proposal))
            if not options:
                record[key] = {
                    "reduction_mwh": 0.0,
                    **({"failures": failures} if failures else {}),
                    **(
                        {"decision_elapsed_seconds": decision_seconds}
                        if record_feedback
                        else {}
                    ),
                    **(
                        {"feedback_elapsed_seconds": feedback_seconds}
                        if enforce_deadline
                        else {}
                    ),
                    **(
                        {"admitted_forecast_ac": forecast_ac_proofs}
                        if forecast_admission
                        else {}
                    ),
                }
                if args.verify_all and firm_limit != args.verify_rating_command:
                    verified.append(
                        _replay_candidate(
                            network,
                            model,
                            packet,
                            None,
                            minute=record_minute,
                            observed_at=initial_command_second,
                            peak_at=0,
                            use_certified_losses=bool(args.use_downstream_loss_bounds),
                            ac_group_seconds=args.ac_group_seconds,
                            line_meters=line_meters,
                        )
                    )
                continue
            chosen_peak, best = max(
                options, key=lambda item: item[1].left_sample_energy_mwh
            )
            record[key] = {
                "reduction_mwh": best.left_sample_energy_mwh,
                **({"peak_second": chosen_peak} if not seconds else {}),
                **({"adopted_seconds": adopted} if record_feedback else {}),
                **(
                    {"decision_elapsed_seconds": decision_seconds}
                    if record_feedback
                    else {}
                ),
                **(
                    {"feedback_elapsed_seconds": feedback_seconds}
                    if enforce_deadline
                    else {}
                ),
                **(
                    {"admitted_forecast_ac": forecast_ac_proofs}
                    if forecast_admission
                    else {}
                ),
                **({"failures": failures} if record_feedback and failures else {}),
            }
            if firm_limit == args.verify_rating_command:
                continue
            if args.verify_all:
                verified.append(
                    _replay_candidate(
                        network,
                        model,
                        packet,
                        best,
                        minute=record_minute,
                        observed_at=initial_command_second,
                        peak_at=chosen_peak,
                        use_certified_losses=bool(args.use_downstream_loss_bounds),
                        ac_group_seconds=args.ac_group_seconds,
                        line_meters=line_meters,
                    )
                )
            elif args.verify_top:
                candidates.append(
                    (
                        best.left_sample_energy_mwh,
                        record_minute,
                        chosen_peak,
                        best,
                        packet,
                    )
                )
                candidates.sort(key=lambda item: item[0], reverse=True)
                del candidates[args.verify_top :]
        coverage = len(records) * packet_minutes
        if coverage % (30 if args.verify_all else 120) == 0:
            print(f"Processed {coverage}/{len(wanted)} minutes", flush=True)
    if pending:
        raise ValueError("renewable replay has an unfinished packet")
    for _, minute, peak_at, proposal, packet in candidates:
        verified.append(
            _replay_candidate(
                network,
                model,
                packet,
                proposal,
                minute=minute,
                observed_at=initial_command_second,
                peak_at=peak_at,
                use_certified_losses=bool(args.use_downstream_loss_bounds),
                ac_group_seconds=args.ac_group_seconds,
                line_meters=line_meters,
            )
        )
    result = {
        "scope": (
            "causal_segmented_renewable_research_model_study"
            if seconds
            else "causal_two_command_renewable_research_model_study"
        ),
        "plan_sha256": sha256(plan_raw).hexdigest(),
        "case_sha256": sha256(case_raw).hexdigest(),
        "request_sha256": sha256(request_raw).hexdigest(),
        "code_sha256": code_hash,
        "model_sha256": model_hash,
        **({"segmented_model_sha256": segmented_hash} if segmented_hash else {}),
        "experiment_sha256": probe_hash,
        "runtime_versions": research_runtime(),
        "input_policy": {
            **policy.model_dump(mode="json"),
            "step_seconds": policy.step_seconds,
        },
        "elapsed_seconds": perf_counter() - started,
        "observe_second": first_observation,
        "initial_feedback_delay_seconds": initial_delay,
        "initial_command_second": initial_command_second,
        "pre_observation_plan": preplan,
        "packet_minutes": packet_minutes,
        "refresh_seconds": refresh_seconds,
        "feedback_delay_seconds": feedback_delay,
        "feedback_deadline_enforced": enforce_deadline,
        **forecast_hashes,
        **(
            {"knots_seconds": seconds}
            if seconds
            else {"peak_choices_seconds": peak_choices}
        ),
        "receiving_margin_mw": margin,
        "verified_command_limit": "nameplate"
        if args.verify_rating_command
        else "firm_segment",
        "verified_selection": "all_requested_minutes"
        if args.verify_all
        else "highest_estimated_savings",
        "allow_redistribution": bool(args.allow_redistribution),
        "downstream_loss_bounds": bool(args.use_downstream_loss_bounds),
        "loss_cap_limit": loss_cap_limit,
        "ac_group_seconds": args.ac_group_seconds,
        "windows": windows,
        "minutes": records,
        "verified": verified,
        "expected_native_intervals": len(backup.commands) * 60,
        "reference_native_line_metering": line_meters[0]
        .result()
        .model_dump(mode="json"),
        "corrected_native_line_metering": line_meters[1]
        .result()
        .model_dump(mode="json"),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
