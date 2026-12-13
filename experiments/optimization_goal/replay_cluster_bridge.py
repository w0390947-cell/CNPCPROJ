"""Rebuild and replay a bounded redispatch window from calibrated Yan'an inputs."""

import argparse
import json
from dataclasses import dataclass, replace
from hashlib import sha256
from math import isfinite
from pathlib import Path

from oilfield_energy.kernel.enclosures import lower
from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    DailyPowerFactorLine,
    metered_receiving_branches,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.modules.resources.api import midpoint_state, point_box, tube_hull
from oilfield_energy.modules.resources.contracts import DeviceBox, TubeCommand
from oilfield_energy.modules.studies.contracts import ExecutionTrace, SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    ClusterSafetyController,
    bind_cluster_domain,
    certify_cluster_finite_step,
    cluster_continuation_box_at,
    cluster_finite_continuation,
    cluster_model_at,
    cluster_nodal_demands,
    project_cluster_endpoints,
    verify_cluster_continuation,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterContinuation,
    ClusterRegionDomain,
    ClusterSafetyDomain,
    JointPathCertificate,
)
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.measure_yanan_cluster_objectives import (
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)

from .cluster_bridge_source import ArchivedBridgeWindow, read_bridge_window
from .cluster_bridge_trace import ClusterBridgeTrace
from .cluster_feeder_reactive import balance_feeder_reactive_power
from .cluster_redistribution import limit_renewable_return_ramp, redistribute_renewable_command
from .fast_renewable_return import held_command_for_endpoint
from .replay_single_linear import downstream_buses, minimum_net_demand


@dataclass(frozen=True)
class ReceivingFeeder:
    index: int
    buses: tuple[int, ...]
    devices: tuple[int, ...]


def mapped_receiving_feeders(
    network: RadialEnvelope,
    device_buses: tuple[str, ...],
    branch_ids: tuple[str, ...],
    lines: tuple[DailyPowerFactorLine, ...],
) -> dict[str, ReceivingFeeder]:
    subtrees = downstream_buses(network)
    positions = tuple(network.buses.index(bus) for bus in device_buses)
    return {
        branch_ids[j]: ReceivingFeeder(
            j,
            subtrees[j],
            tuple(k for k, bus in enumerate(positions) if bus in subtrees[j]),
        )
        for j in metered_receiving_branches(network, branch_ids, lines)
    }


def receiving_lower_mw(
    trace: ExecutionTrace,
    feeders: dict[str, ReceivingFeeder],
) -> dict[str, float]:
    return {
        name: lower(minimum_net_demand(trace, feeder.buses, feeder.devices))
        for name, feeder in feeders.items()
    }


def _protected_root_receiving(
    region: ClusterRegionDomain,
    opening: DeviceBox,
    step: JointPathCertificate,
    region_index: int,
    minute: int,
) -> tuple[float, ...]:
    forecast = region.forecasts[minute]
    before, _ = cluster_nodal_demands(region, opening, forecast)
    after, _ = cluster_nodal_demands(region, step.endpoints[region_index], forecast)
    bounds = receiving_active_lower_bounds(
        region.network,
        before,
        after,
        step.networks[region_index].branch_current_pu_bounds,
    )
    return tuple(
        lower_mw
        for lower_mw, branch in zip(bounds, region.network.branches, strict=True)
        if branch.parent == region.network.slack
    )


def _admit_reactive_adjustment(
    domain: ClusterSafetyDomain,
    current: tuple[DeviceBox, ...],
    commands: tuple[TubeCommand, ...],
    step: JointPathCertificate,
    region_index: int,
    minute: int,
    balanced: TubeCommand,
    *,
    backtrack: bool,
) -> tuple[tuple[TubeCommand, ...], JointPathCertificate, str]:
    """Use a modified Q command only with an independent full-step certificate."""
    local = commands[region_index]
    if local.p_mw != balanced.p_mw:
        raise ValueError("reactive adjustment requires the same active dispatch")
    if local.q_mvar == balanced.q_mvar:
        return commands, step, "unchanged"
    region = domain.regions[region_index]
    previous_bounds = _protected_root_receiving(
        region, current[region_index], step, region_index, minute
    )
    outcome = "unchanged"
    for fraction in (1.0, 0.5, 0.25, 0.125) if backtrack else (1.0,):
        compensated = (
            balanced
            if fraction == 1
            else TubeCommand(
                p_mw=local.p_mw,
                q_mvar=tuple(
                    original + fraction * (target - original)
                    for original, target in zip(local.q_mvar, balanced.q_mvar, strict=True)
                ),
            )
        )
        candidate = (*commands[:region_index], compensated, *commands[region_index + 1 :])
        try:
            proof = certify_cluster_finite_step(domain, current, candidate, minute)
            candidate_bounds = _protected_root_receiving(
                region, current[region_index], proof, region_index, minute
            )
            if any(
                actual < min(0, previous)
                for previous, actual in zip(previous_bounds, candidate_bounds, strict=True)
            ):
                raise ValueError("candidate weakened the lower bound on feeder receiving power")
        except ValueError as exc:
            outcome = str(exc)
            continue
        return candidate, proof, "accepted" if fraction == 1 else f"accepted {fraction}"
    return commands, step, outcome


def _certify_feeder_return(
    domain: ClusterSafetyDomain,
    current: tuple[DeviceBox, ...],
    retained: tuple[TubeCommand, ...],
    projected: TubeCommand,
    region_index: int,
    minute: int,
) -> tuple[tuple[TubeCommand, ...], JointPathCertificate]:
    """Backtrack from the projected return toward the present renewable output."""
    region = domain.regions[region_index]
    state = midpoint_state(current[region_index])
    hold_p = tuple(
        actual if device.kind in ("wind", "pv") else reference
        for device, actual, reference in zip(
            region.devices.resources, state.p_mw, retained[region_index].p_mw, strict=True
        )
    )
    failure = "no certified return command"
    for share in (1.0, 0.5, 0.25, 0.125, 0.0):
        candidate = TubeCommand(
            p_mw=tuple(a + share * (b - a) for a, b in zip(hold_p, projected.p_mw, strict=True)),
            q_mvar=tuple(
                a + share * (b - a) for a, b in zip(state.q_mvar, projected.q_mvar, strict=True)
            ),
        )
        commands = (*retained[:region_index], candidate, *retained[region_index + 1 :])
        try:
            proof = certify_cluster_finite_step(domain, current, commands, minute)
            if (
                min(
                    _protected_root_receiving(
                        region, current[region_index], proof, region_index, minute
                    )
                )
                < 0
            ):
                raise ValueError("return does not prove feeder receiving direction")
        except ValueError as exc:
            failure = str(exc)
            continue
        return commands, proof
    raise ValueError(failure)


def scoped_domain(
    source: ClusterSafetyDomain, start: int, stop: int, opening: tuple[DeviceBox, ...]
) -> ClusterSafetyDomain:
    """Build a finite forecast with the next declared observation envelope."""
    if (
        not 0 <= start < stop <= len(source.regions[0].forecasts)
        or source.policy.terminal_boundary != "study_end"
        or source.device_command_events
    ):
        raise ValueError("the experiment requires a finite window without scripted device commands")
    horizon = min(stop + 1, len(source.regions[0].forecasts))
    regions = tuple(
        r.model_copy(
            update={
                "forecasts": r.forecasts[start:horizon],
                "initial": midpoint_state(box),
                "startup": None,
            }
        )
        for r, box in zip(source.regions, opening, strict=True)
    )
    targets = tuple(
        target.model_copy(update={"minute": target.minute - start})
        for target in source.energy_targets
        if start < target.minute <= horizon
    )
    return bind_cluster_domain(
        ClusterSafetyDomain.model_validate(
            {
                **source.model_dump(),
                "regions": regions,
                "energy_targets": targets,
            }
        )
    )


def rebuild_window(
    domain: ClusterSafetyDomain,
    archived: ArchivedBridgeWindow,
    start: int,
    region_index: int,
    redispatch_mw: dict[str, float] | None,
    target_end: int,
    release_minutes: int,
    *,
    adaptive_margin_mw: float | None = None,
    retain_opening_box: bool = False,
    reactive_outcomes: dict[int, str] | None = None,
    weight_reactive_by_active_power: bool = False,
    backtrack_reactive: bool = False,
    preserve_reference_active: bool = False,
    restore_reference_reactive: bool = False,
    feeder_margins_mw: dict[int, float] | None = None,
) -> ClusterContinuation:
    """Certify every replay command under the new clock and physical context."""
    initial = (
        archived.opening
        if retain_opening_box
        else tuple(point_box(region.initial) for region in domain.regions)
    )
    region = domain.regions[region_index]
    current = initial
    commands: list[tuple[TubeCommand, ...]] = []
    steps: list[JointPathCertificate] = []
    release_end = target_end + release_minutes
    redispatch_targets: dict[str, float] = {} if redispatch_mw is None else redispatch_mw
    for minute in range(len(region.forecasts)):
        absolute = start + minute
        retained = archived.commands[minute]
        command = retained
        if adaptive_margin_mw is not None and absolute < target_end:
            try:
                local = (
                    retained[region_index]
                    if preserve_reference_active and not feeder_margins_mw
                    else redistribute_renewable_command(
                        region,
                        midpoint_state(current[region_index]),
                        retained[region_index],
                        minute,
                        adaptive_margin_mw,
                        feeder_margins_mw=feeder_margins_mw,
                    )
                )
                command = (
                    *retained[:region_index],
                    local,
                    *retained[region_index + 1 :],
                )
                step = certify_cluster_finite_step(domain, current, command, minute)
            except ValueError as exc:
                raise ValueError(
                    f"adaptive redistribution unproven at minute {absolute}: {exc}"
                ) from exc
            if reactive_outcomes is not None:
                try:
                    balanced = balance_feeder_reactive_power(
                        region,
                        midpoint_state(current[region_index]),
                        local,
                        minute,
                        preserve_total_svg_q=True,
                        weight_by_active_power=weight_reactive_by_active_power,
                    )
                    command, step, reactive_outcomes[absolute] = _admit_reactive_adjustment(
                        domain,
                        current,
                        command,
                        step,
                        region_index,
                        minute,
                        balanced,
                        backtrack=backtrack_reactive,
                    )
                except ValueError as exc:
                    reactive_outcomes[absolute] = str(exc)
        elif (preserve_reference_active and not feeder_margins_mw) or (
            redispatch_mw is None and adaptive_margin_mw is None
        ):
            step = certify_cluster_finite_step(domain, current, command, minute)
        else:
            targets = tuple(
                TubeCommand(p_mw=state.p_mw, q_mvar=state.q_mvar)
                for state in map(midpoint_state, archived.endpoints[minute])
            )
            aims = targets
            if adaptive_margin_mw is None:
                desired = targets[region_index]
                share = min(1.0, max(0.0, (release_end - absolute) / (release_minutes + 1)))
                desired = desired.model_copy(
                    update={
                        "p_mw": tuple(
                            value
                            + share * (redispatch_targets.get(device.resource_id, value) - value)
                            for device, value in zip(
                                region.devices.resources, desired.p_mw, strict=True
                            )
                        )
                    }
                )
                aims = (*targets[:region_index], desired, *targets[region_index + 1 :])
            trial = project_cluster_endpoints(
                domain, tuple(map(midpoint_state, current)), minute, aims
            )[region_index]
            trial = trial.model_copy(
                update={
                    "p_mw": tuple(
                        power if device.kind in ("wind", "pv") else original
                        for device, power, original in zip(
                            region.devices.resources,
                            trial.p_mw,
                            retained[region_index].p_mw,
                            strict=True,
                        )
                    )
                }
            )
            if feeder_margins_mw:
                trial = limit_renewable_return_ramp(region, minute, current[region_index], trial)
            projected = (*retained[:region_index], trial, *retained[region_index + 1 :])
            if adaptive_margin_mw is not None:
                archived_start = archived.endpoints[minute - 1][region_index]
                within_retained = tube_hull(archived_start, current[region_index]) == archived_start
                command = retained if within_retained else projected
                try:
                    if feeder_margins_mw and not within_retained:
                        command, step = _certify_feeder_return(
                            domain, current, retained, trial, region_index, minute
                        )
                    else:
                        step = certify_cluster_finite_step(domain, current, command, minute)
                except ValueError as projected_error:
                    if within_retained:
                        raise
                    command = retained
                    try:
                        step = certify_cluster_finite_step(domain, current, command, minute)
                    except ValueError as retained_error:
                        raise ValueError(
                            f"return unproven at minute {absolute}: projected {projected_error}, "
                            f"retained {retained_error}"
                        ) from retained_error
            elif absolute >= release_end:
                try:
                    step = certify_cluster_finite_step(domain, current, retained, minute)
                except ValueError:
                    command = projected
                    step = certify_cluster_finite_step(domain, current, command, minute)
            else:
                command = projected
                step = certify_cluster_finite_step(domain, current, command, minute)
        if absolute >= target_end and restore_reference_reactive and reactive_outcomes is not None:
            endpoint = archived.endpoints[minute][region_index]
            if tube_hull(endpoint, step.endpoints[region_index]) != endpoint:
                model = cluster_model_at(region, minute)
                before = midpoint_state(current[region_index])
                goal = midpoint_state(endpoint)
                current_reference = command[region_index]
                q_mvar = tuple(
                    held_command_for_endpoint(q0, q1, model.alpha_q, model.settling_resolution)
                    if device.kind == "svg"
                    else retained_q
                    for device, q0, q1, retained_q in zip(
                        model.resources,
                        before.q_mvar,
                        goal.q_mvar,
                        current_reference.q_mvar,
                        strict=True,
                    )
                )
                goal_command = TubeCommand(p_mw=current_reference.p_mw, q_mvar=q_mvar)
                command, step, outcome = _admit_reactive_adjustment(
                    domain,
                    current,
                    command,
                    step,
                    region_index,
                    minute,
                    goal_command,
                    backtrack=backtrack_reactive,
                )
                reactive_outcomes[absolute] = f"return {outcome}"
        if (
            feeder_margins_mw
            and min(
                _protected_root_receiving(region, current[region_index], step, region_index, minute)
            )
            < 0
        ):
            raise ValueError(f"feeder receiving direction is unproven at minute {absolute}")
        commands.append(command)
        steps.append(step)
        current = step.endpoints
    return cluster_finite_continuation(domain, 0, initial, tuple(commands), tuple(steps))


def bind_execution_start(
    domain: ClusterSafetyDomain, plan: ClusterContinuation
) -> ClusterContinuation:
    """Keep the certified command sequence and bind the controller's declared startup point."""
    initial = tuple(point_box(region.initial) for region in domain.regions)
    if plan.initial == initial:
        return plan
    if any(
        tube_hull(enclosing, point) != enclosing
        for enclosing, point in zip(plan.initial, initial, strict=True)
    ):
        raise ValueError("the replay startup point falls outside the window opening box")
    current = initial
    steps: list[JointPathCertificate] = []
    for minute, command in enumerate(plan.commands):
        step = certify_cluster_finite_step(domain, current, command, minute)
        steps.append(step)
        current = step.endpoints
    return cluster_finite_continuation(domain, 0, initial, plan.commands, tuple(steps))


def _reference_window(
    report_path: Path,
    source: ClusterSafetyDomain,
    archived: ArchivedBridgeWindow,
    case_revision: str,
    start: int,
    stop: int,
) -> tuple[ArchivedBridgeWindow, str]:
    """Slice the archived active bridge after checking its frozen input binding."""
    report = json.loads(report_path.read_bytes())
    base_start, base_stop = report["window"]
    adaptive = report["cases"]["adaptive"]
    raw = report_path.with_name(adaptive["scoped_plan_file"]).read_bytes()
    digest = sha256(raw).hexdigest()
    if (
        digest != adaptive["scoped_plan_sha256"]
        or report["original_case_sha256"] != case_revision
        or report["original_proof_sha256"] != archived.proof_sha256
        or not base_start <= start < stop < base_stop
    ):
        raise ValueError("the supplied active reference does not cover the matching frozen window")
    stored = json.loads(raw)
    plan = ClusterContinuation.model_validate(stored["continuation"])
    parent = ClusterSafetyDomain.model_validate(stored["domain"])
    if (
        plan.start_minute != 0
        or plan.valid_until_minute != adaptive["verified_forecast_minutes"]
        or plan.context_id != parent.context_id
        or parent.context_id
        != scoped_domain(source, base_start, base_stop, plan.initial).context_id
        or len(plan.commands) < stop + 1 - base_start
    ):
        raise ValueError("the active reference continuation does not match the forecast clock")
    first, last = start - base_start, stop + 1 - base_start
    return (
        replace(
            archived,
            opening=cluster_continuation_box_at(plan, first),
            commands=plan.commands[first:last],
            endpoints=tuple(step.endpoints for step in plan.steps[first:last]),
        ),
        digest,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("redispatch", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--start", type=int, default=744)
    parser.add_argument("--stop", type=int, default=765)
    parser.add_argument("--target-end", type=int, default=752)
    parser.add_argument("--release-minutes", type=int, default=3)
    parser.add_argument("--headroom-mw", type=float, default=0.03)
    parser.add_argument(
        "--feeder-margin",
        nargs=2,
        action="append",
        metavar=("BRANCH", "MW"),
        default=[],
        help="raise a calibrated Shaji receiving target for the adaptive active redistribution",
    )
    parser.add_argument("--forecast-only", action="store_true")
    parser.add_argument(
        "--archive-native-steps",
        action="store_true",
        help="stream complete native steps to compressed evidence beside the output",
    )
    parser.add_argument(
        "--meter-all-regions",
        action="store_true",
        help="include every declared regional station terminal and mapped tie terminal",
    )
    parser.add_argument("--retain-opening-box", action="store_true")
    parser.add_argument(
        "--active-reference-report",
        type=Path,
        help="scope the replay from a previously certified adaptive active plan",
    )
    parser.add_argument(
        "--balance-feeder-reactive",
        action="store_true",
        help="test SVG compensation after the active redispatch, with independent readmission",
    )
    parser.add_argument(
        "--weight-reactive-by-active-power",
        action="store_true",
        help="prioritize reducing |Q|/|P| on lightly loaded feeders during reactive balancing",
    )
    parser.add_argument(
        "--backtrack-reactive",
        action="store_true",
        help="independently check smaller reactive corrections after a full candidate is rejected",
    )
    parser.add_argument(
        "--restore-reference-reactive",
        action="store_true",
        help="reconstruct reference SVG endpoint outputs after the compensation window",
    )
    parser.add_argument(
        "--adaptive",
        action="store_true",
        help="construct a new redispatch before the return phase",
    )
    parser.add_argument(
        "--adaptive-only",
        action="store_true",
        help="run the adaptive case without repeating the separately recorded comparison",
    )
    parser.add_argument(
        "--stream-archive",
        action="store_true",
        help="read the bridge slice using ijson",
    )
    args = parser.parse_args()
    if not args.start < args.target_end <= args.target_end + args.release_minutes < args.stop:
        parser.error("expected a redispatch segment, release and retained return segment")
    if not isfinite(args.headroom_mw) or args.headroom_mw < 0:
        parser.error("receiver headroom must be a finite nonnegative MW value")
    if args.adaptive_only and not args.adaptive:
        parser.error("a standalone adaptive case requires adaptive redistribution")
    if args.feeder_margin and not args.adaptive:
        parser.error("feeder-specific margins require adaptive redistribution")
    if args.balance_feeder_reactive and not args.adaptive:
        parser.error("feeder reactive balancing requires adaptive redistribution")
    if args.weight_reactive_by_active_power and not args.balance_feeder_reactive:
        parser.error("active-power weighting requires feeder reactive balancing")
    if args.backtrack_reactive and not args.balance_feeder_reactive:
        parser.error("reactive backtracking requires feeder reactive balancing")
    if args.restore_reference_reactive and not (
        args.balance_feeder_reactive and args.active_reference_report
    ):
        parser.error(
            "restoring reference reactive power requires a bound reference and reactive balancing"
        )
    if args.archive_native_steps and args.forecast_only:
        parser.error("native step archiving requires a native replay")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise FileExistsError(args.output)
    experiment_hash = sha256(Path(__file__).read_bytes()).hexdigest()
    sampling = SecondInputPolicy(step_seconds=1)
    frozen, inputs, prepared = prepare_yanan_objective_case(args.catalog, sampling)
    old = read_bridge_window(args.archive, args.start, args.stop, streamed=args.stream_archive)
    old_hash = old.proof_sha256
    source = bind_cluster_domain(prepared.domain)
    original_policy = source.policy.model_copy(update={"finite_affine_ac": False})
    historical = bind_cluster_domain(source.model_copy(update={"policy": original_policy}))
    if old.proof_context_id != historical.context_id or old.proof_stop != len(
        source.regions[0].forecasts
    ):
        raise ValueError("archived commands differ from the calibrated physical domain or clock")
    candidate_raw = args.redispatch.read_bytes()
    candidate = json.loads(candidate_raw)
    if candidate["proof_sha256"] != old_hash:
        raise ValueError("redistribution was calculated for another archive")
    (trial,) = (
        row
        for row in candidate["trials"]
        if row["headroom_mw"] == args.headroom_mw and row["forecast_ac"] == "certified"
    )
    reference_digest = None
    if args.active_reference_report is not None:
        old, reference_digest = _reference_window(
            args.active_reference_report, source, old, frozen.revision, args.start, args.stop
        )
    domain = scoped_domain(source, args.start, args.stop, old.opening)
    (i,) = (i for i, region in enumerate(domain.regions) if region.region == "SHAJI")
    region = domain.regions[i]
    studies = {name: profile.study for name, profile in inputs.profiles}
    identity = prepared.identities[i]
    selected = mapped_receiving_feeders(
        region.network,
        tuple(device.bus for device in region.devices.resources),
        identity.branch_ids,
        studies[region.region].daily_power_factor_lines,
    )
    if len(selected) != 3:
        raise ValueError("expected three calibrated Sha Ji receiving terminals")
    feeder_margins: dict[int, float] = {}
    for name, raw_margin in args.feeder_margin:
        if name not in selected or selected[name].index in feeder_margins:
            parser.error("expected a different calibrated Shaji root branch for each extra margin")
        try:
            margin = float(raw_margin)
        except ValueError:
            parser.error("feeder margin must be a finite MW number")
        if not isfinite(margin) or margin < args.headroom_mw:
            parser.error("feeder margin must not be lower than the base receiving margin")
        feeder_margins[selected[name].index] = margin
    regional_feeders = (
        {
            local.region: mapped_receiving_feeders(
                local.network,
                tuple(device.bus for device in local.devices.resources),
                local_identity.branch_ids,
                yanan_line_meter_points(
                    local.region, studies[local.region].daily_power_factor_lines
                ),
            )
            for local, local_identity in zip(domain.regions, prepared.identities, strict=True)
        }
        if args.meter_all_regions
        else {}
    )
    target_box = old.endpoints[int(args.stop) - int(args.start) - 1]
    cases: dict[str, object] = {}
    method = "adaptive" if args.adaptive else "redispatched"
    targets_by_case = (
        (method, trial["candidate_p_mw"]),
        ("retained", None),
    )
    selected_cases = targets_by_case[:1] if args.adaptive_only else targets_by_case
    for name, targets in selected_cases:
        case: dict[str, object] = {}
        cases[name] = case
        reactive_outcomes: dict[int, str] | None = None
        if args.balance_feeder_reactive and name == "adaptive":
            reactive_outcomes = {}
            case["reactive_outcomes"] = reactive_outcomes
        try:
            plan = rebuild_window(
                domain,
                old,
                args.start,
                i,
                targets,
                args.target_end,
                args.release_minutes,
                adaptive_margin_mw=args.headroom_mw if name == "adaptive" else None,
                retain_opening_box=bool(args.retain_opening_box),
                reactive_outcomes=reactive_outcomes,
                weight_reactive_by_active_power=bool(args.weight_reactive_by_active_power),
                backtrack_reactive=bool(args.backtrack_reactive),
                preserve_reference_active=reference_digest is not None,
                restore_reference_reactive=bool(args.restore_reference_reactive),
                feeder_margins_mw=feeder_margins if name == "adaptive" else None,
            )
            case["verified_forecast_minutes"] = verify_cluster_continuation(domain, plan)
            if reactive_outcomes is not None:
                case["changed_reactive_minutes"] = sum(
                    outcome.startswith("accepted") for outcome in reactive_outcomes.values()
                )
        except ValueError as exc:
            case["forecast_failure"] = str(exc)
            print(name, ascii(str(exc)), flush=True)
            continue
        plan_output = args.output.with_suffix(f".{name}.plan.json")
        proof_bytes = json.dumps(
            {
                "domain": domain.model_dump(mode="json"),
                "continuation": plan.model_dump(mode="json"),
            },
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        with plan_output.open("xb") as proof_file:
            proof_file.write(proof_bytes)
        case["scoped_plan_sha256"] = sha256(proof_bytes).hexdigest()
        case["scoped_plan_file"] = plan_output.name
        terminal = cluster_continuation_box_at(plan, args.stop - args.start)
        case["forecast_end_is_in_retained_box"] = all(
            tube_hull(retained, result) == retained
            for retained, result in zip(target_box, terminal, strict=True)
        )
        if args.forecast_only:
            print(name, "forecast rejoin", case["forecast_end_is_in_retained_box"], flush=True)
            continue
        try:
            startup_plan = bind_execution_start(domain, plan)
            controller = ClusterSafetyController(
                domain, build_finite_backup=lambda _, plan=startup_plan: plan
            )
        except ValueError as exc:
            case["execution_start_failure"] = str(exc)
            print(name, "execution startup", ascii(str(exc)), flush=True)
            continue
        if startup_plan is not plan:
            startup_bytes = startup_plan.model_dump_json().encode("utf-8")
            case["startup_point_continuation_sha256"] = sha256(startup_bytes).hexdigest()
            if args.archive_native_steps:
                startup_file = args.output.with_suffix(f".{name}.startup.plan.json")
                with startup_file.open("xb") as startup_evidence:
                    startup_evidence.write(startup_bytes)
                case["startup_point_continuation_file"] = startup_file.name
        line_meters: dict[str, DailyLineMeter] = {}
        for regional, regional_identity, source_region in zip(
            domain.regions, prepared.identities, source.regions, strict=True
        ):
            if regional.region != region.region and not args.meter_all_regions:
                continue
            study = studies[regional.region]
            lines = study.daily_power_factor_lines
            if args.meter_all_regions:
                lines = yanan_line_meter_points(regional.region, lines)
            line_meters[regional.region] = DailyLineMeter(
                lines,
                regional.network,
                regional_identity.branch_ids,
                study.start,
                len(source_region.forecasts),
            )
        rows: list[dict[str, object]] = []
        case["minutes"] = rows
        native_archive = (
            ClusterBridgeTrace(args.output.with_suffix(f".{name}.native-steps.jsonl.gz"))
            if args.archive_native_steps
            else None
        )
        for minute in range(args.stop - args.start):
            absolute = args.start + minute
            external = prepared.external(absolute)
            if any(cycle.event_ids for cycle in external):
                raise ValueError("window contains undeclared external events")
            local = tuple(
                cycle.model_copy(update={"start_second": minute * 60}) for cycle in external
            )
            step = controller.advance(prepared.observe(absolute), None, external=local)
            if native_archive is not None:
                native_archive.append(step)
                # Advance uses the current step for recertification. Earlier full
                # native steps are persisted here before releasing them in this replay.
                del controller.steps[:-1]
            if controller.failure:
                case["execution_failure"] = controller.failure
                break
            trace = step.simulation[i]
            global_traces = tuple(
                trace.model_copy(update={"start_seconds": absolute * 60, "external": cycle})
                for trace, cycle in zip(step.simulation, external, strict=True)
            )
            global_step = step.model_copy(update={"minute": absolute, "simulation": global_traces})
            metrics = meter_cluster_minute(
                global_step, domain.regions, studies, line_meters=line_meters
            )
            forecast = region.forecasts[minute]
            start_p, _ = cluster_nodal_demands(region, point_box(step.before[i]), forecast)
            final_p, _ = cluster_nodal_demands(region, step.path.endpoints[i], forecast)
            forecast_bounds = receiving_active_lower_bounds(
                region.network,
                start_p,
                final_p,
                step.path.networks[i].branch_current_pu_bounds,
            )
            certified_seconds = sum(trace.interval_certified)
            rows.append(
                {
                    "minute": absolute,
                    "certified_seconds": certified_seconds,
                    "metrics": metrics.model_dump(),
                    "forecast_receiving_lower_mw": {
                        name: forecast_bounds[feeder.index] for name, feeder in selected.items()
                    },
                    "actual_receiving_lower_mw": receiving_lower_mw(trace, selected),
                    **(
                        {
                            "certified_seconds_by_region": {
                                r.region: sum(local_trace.interval_certified)
                                for r, local_trace in zip(
                                    domain.regions, step.simulation, strict=True
                                )
                            },
                            "actual_receiving_lower_mw_by_region": {
                                r.region: receiving_lower_mw(
                                    local_trace, regional_feeders[r.region]
                                )
                                for r, local_trace in zip(
                                    domain.regions, step.simulation, strict=True
                                )
                            },
                        }
                        if regional_feeders
                        else {}
                    ),
                }
            )
            print(name, absolute, certified_seconds, flush=True)
        if native_archive is not None:
            case["native_step_archive"] = native_archive.manifest()
        case["line_metering"] = line_meters[region.region].result().model_dump(mode="json")
        if args.meter_all_regions:
            case["regional_line_metering"] = {
                name: meter.result().model_dump(mode="json") for name, meter in line_meters.items()
            }
        case["actual_end_is_in_retained_box"] = controller.minute == args.stop - args.start and all(
            tube_hull(retained, point_box(state)) == retained
            for retained, state in zip(target_box, controller.states, strict=True)
        )
    report = {
        "scope": (
            "bounded_cluster_forecast"
            if args.forecast_only
            else "bounded_native_second_cluster_replay"
        ),
        "original_case_sha256": frozen.revision,
        "original_proof_sha256": old_hash,
        "redispatch_sha256": sha256(candidate_raw).hexdigest(),
        "experiment_sha256": experiment_hash,
        "code_sha256": frozen.code_sha256,
        "runtime": frozen.runtime_versions,
        "scope_context_id": domain.context_id,
        "native_input_policy": {
            **sampling.model_dump(),
            "step_seconds": sampling.step_seconds,
        },
        "window": [args.start, args.stop],
        "target_end": args.target_end,
        "release_minutes": args.release_minutes,
        "headroom_mw": args.headroom_mw,
        "retain_opening_box": bool(args.retain_opening_box),
        "balance_feeder_reactive": bool(args.balance_feeder_reactive),
        "weight_reactive_by_active_power": bool(args.weight_reactive_by_active_power),
        "backtrack_reactive": bool(args.backtrack_reactive),
        "restore_reference_reactive": bool(args.restore_reference_reactive),
        "feeder_margins_mw": {
            name: feeder_margins[point.index]
            for name, point in selected.items()
            if point.index in feeder_margins
        },
        **({"active_reference_plan_sha256": reference_digest} if reference_digest else {}),
        "cases": cases,
    }
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
