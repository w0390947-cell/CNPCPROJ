"""Screen joint active-power trajectories on radial feeders using the frozen forecast."""

import argparse
import json
from collections.abc import Callable, Mapping
from dataclasses import asdict
from hashlib import sha256
from importlib.metadata import version
from math import fsum, isfinite
from pathlib import Path

from oilfield_energy.bootstrap.adapters.single_fleet_execution import display_forecast
from oilfield_energy.bootstrap.adapters.single_fleet_input import prepare_interval_profile
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import (
    FeederActivePlan,
    FeederActiveSettings,
    FeederClippingMode,
    ObservedActiveInputs as ObservedActiveInputs,
)
from oilfield_energy.modules.dispatch.highs import (
    FEEDER_ACTIVE_MIP_RELATIVE_GAP,
    FEEDER_CAPACITY_BOUND_ROUNDOFF_MW,
    FEEDER_CLIPPING_MODE_COMPARISON_MW,
    solve_feeder_active_plan,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceState,
    TubeCommand,
)
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import ExternalCycle, SecondInputPolicy
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import prepare_feeder_active_horizon
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

from .native_affine_envelopes import affine_upper_limit_vertices
from .replay_single_linear import downstream_buses


def observed_minute_inputs(
    external: Callable[[int], ExternalCycle],
    domain: UnifiedDomain,
    *,
    measure_load: bool,
    enforce_left_grid: bool = False,
) -> ObservedActiveInputs:
    """Measure minute minima and left-sample mean load on the original clock."""
    expected_ids = tuple(row.resource_id for row in domain.devices.resources)
    network = domain.network
    subtrees = downstream_buses(network)
    load_rows: dict[int, list[tuple[float, float]]] = {
        i: []
        for i, branch in enumerate(network.branches)
        if measure_load and branch.parent == network.slack
    }
    rows: list[tuple[float, ...]] = []
    renewable_limits: list[tuple[tuple[tuple[int, float], ...], ...]] = []
    load_limits: dict[int, list[tuple[tuple[int, float], ...]]] = {
        branch: [] for branch in load_rows
    }
    closing_loads: dict[int, list[float]] = {branch: [] for branch in load_rows}
    final_availability: tuple[float, ...] = ()
    if enforce_left_grid and not measure_load:
        raise ValueError("native grid limits require the recorded load and availability")
    for minute in range(len(domain.forecasts)):
        cycle = external(minute)
        if cycle.resource_ids != expected_ids or cycle.bus_ids != network.buses:
            raise ValueError("observed inputs do not match the planning axes")
        held = cycle.samples[:-1]
        if enforce_left_grid:
            rows.append(held[0].available_mw)
            final_availability = cycle.samples[-1].available_mw
            renewable_limits.append(
                tuple(
                    affine_upper_limit_vertices(column) if device.kind in ("wind", "pv") else ()
                    for device, column in zip(
                        domain.devices.resources,
                        zip(*(row.available_mw for row in held), strict=True),
                        strict=True,
                    )
                )
            )
        else:
            rows.append(tuple(map(min, zip(*(row.available_mw for row in held), strict=True))))
        last = cycle.closing_load or cycle.samples[-1]
        for branch, summaries in load_rows.items():
            buses = subtrees[branch]
            values = tuple(fsum(sample.load_p_mw[b] for b in buses) for sample in held)
            closing = fsum(last.load_p_mw[b] for b in buses)
            summaries.append((min(*values, closing), fsum(values) / len(values)))
            if enforce_left_grid:
                load_limits[branch].append(affine_upper_limit_vertices(values))
                right = fsum(cycle.samples[-1].load_p_mw[b] for b in buses)
                closing_loads[branch].append(min(closing, right))
    return ObservedActiveInputs(
        (*rows, final_availability if enforce_left_grid else rows[-1]),
        {key: tuple(value) for key, value in load_rows.items()},
        tuple(renewable_limits),
        {key: tuple(value) for key, value in load_limits.items()} if enforce_left_grid else {},
        {key: tuple(value) for key, value in closing_loads.items()} if enforce_left_grid else {},
    )


def plan_joint_feeder_power(
    domain: UnifiedDomain,
    initial: MultiDeviceState,
    terminal_mwh: Mapping[str, float],
    *,
    sample_seconds: int,
    storage_margin_mwh: float,
    receiving_margin_mw: float,
    solver_seconds: float,
    observed: ObservedActiveInputs | None = None,
    allow_capability_drop_at_switch: bool = False,
    exact_capability_clipping: bool = False,
    fix_clipping_modes: bool = False,
    clip_only_at_held_boundary_minutes: int | None = None,
    aggregate_renewable_ramp: bool = False,
    fixed_storage_commands: tuple[TubeCommand, ...] | None = None,
    terminal_active_mw: Mapping[str, float] | None = None,
    minimize_bill: bool = False,
    feeder_purchase_limits_mwh: Mapping[int, float] | None = None,
) -> dict[int, FeederActivePlan]:
    clipping: FeederClippingMode = "hold_within_availability"
    if (exact_capability_clipping and not allow_capability_drop_at_switch) or (
        fix_clipping_modes and not exact_capability_clipping
    ):
        raise ValueError("switch clipping requires consistent relaxation and exact-mode settings")
    if fix_clipping_modes:
        clipping = "fixed_switch_clip"
    elif exact_capability_clipping:
        clipping = "exact_switch_clip"
    elif allow_capability_drop_at_switch:
        clipping = "relaxed_switch_clip"
    return solve_feeder_active_plan(
        prepare_feeder_active_horizon(domain),
        initial,
        terminal_mwh,
        FeederActiveSettings(
            sample_seconds=sample_seconds,
            storage_margin_mwh=storage_margin_mwh,
            receiving_margin_mw=receiving_margin_mw,
            solver_seconds=solver_seconds,
            clipping=clipping,
            objective="bill" if minimize_bill else "purchased_energy",
            held_switch_period_minutes=clip_only_at_held_boundary_minutes,
            aggregate_renewable_ramp=aggregate_renewable_ramp,
        ),
        observed=observed,
        fixed_storage_commands=fixed_storage_commands,
        terminal_active_mw=terminal_active_mw,
        feeder_purchase_limits_mwh=feeder_purchase_limits_mwh,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("matched_case", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--storage-margin-mwh", type=float, default=0.04)
    parser.add_argument("--receiving-margin-mw", type=float, default=0.005)
    parser.add_argument("--solver-seconds", type=float, default=120)
    parser.add_argument(
        "--minimize-bill",
        action="store_true",
        help="price purchase and storage throughput using the frozen financial inputs",
    )
    parser.add_argument(
        "--feeder-purchase-limit-mwh",
        action="append",
        nargs=2,
        metavar=("BRANCH", "MWH"),
        default=[],
        help="limit a branch's lossless purchased energy on the matched sample clock",
    )
    parser.add_argument(
        "--fix-storage-from-plan",
        action="store_true",
        help="reuse the original certified storage trajectory in the renewable-only screen",
    )
    parser.add_argument(
        "--observed-availability",
        action="store_true",
        help="compare with recorded minute minima in a retrospective diagnostic",
    )
    parser.add_argument(
        "--observed-load",
        action="store_true",
        help="use recorded feeder load minima and sample means in the same retrospective diagnostic",
    )
    parser.add_argument(
        "--observed-affine-left-grid",
        action="store_true",
        help="diagnose affine device paths against each historic left sample and switch boundary",
    )
    parser.add_argument(
        "--allow-capability-drop-at-switch",
        action="store_true",
        help="screen lossless purchase with a relaxation of forced renewable clipping",
    )
    parser.add_argument(
        "--aggregate-renewable-ramp",
        action="store_true",
        help="screen sharing the original wind and PV ramp envelopes within each feeder",
    )
    parser.add_argument(
        "--exact-capability-clipping",
        action="store_true",
        help="use the exact minimum of the nominal output and the next diagnostic capability",
    )
    parser.add_argument(
        "--fix-clipping-modes",
        action="store_true",
        help="screen an exact-clipping candidate with modes selected from the relaxation",
    )
    parser.add_argument(
        "--clip-only-at-held-boundaries",
        action="store_true",
        help="allow exact clipping only at published profile changes on the historical grid",
    )
    args = parser.parse_args()
    purchase_limits: dict[int, float] = {}
    for feeder, value in args.feeder_purchase_limit_mwh:
        try:
            branch, limit = int(feeder), float(value)
        except ValueError:
            parser.error("feeder purchase limits require an integer branch index and MWh")
        if branch < 0 or branch in purchase_limits or not isfinite(limit) or limit < 0:
            parser.error("feeder purchase limits require unique branches and finite nonnegative MWh")
        purchase_limits[branch] = limit
    if args.observed_load and not args.observed_availability:
        parser.error("observed load requires the retrospective availability diagnostic")
    if args.observed_affine_left_grid and not (
        args.observed_load and args.allow_capability_drop_at_switch
    ):
        parser.error("the native left grid requires observed loads and switch clipping")
    if args.exact_capability_clipping and not args.allow_capability_drop_at_switch:
        parser.error("exact clipping requires the capability-drop diagnostic")
    if args.fix_clipping_modes and not args.exact_capability_clipping:
        parser.error("fixed clipping modes require the exact clipping diagnostic")
    if args.clip_only_at_held_boundaries and not (
        args.observed_affine_left_grid and args.exact_capability_clipping
    ):
        parser.error("held boundaries require the historical left grid and exact clipping")
    code_sha256 = source_digest()
    experiment_sha256 = sha256(Path(__file__).read_bytes()).hexdigest()
    raw = args.plan.read_bytes()
    document = json.loads(raw)
    context_raw = (args.matched_case / "context.json").read_bytes()
    context = json.loads(context_raw)
    request = json.loads((args.matched_case / "submission.json").read_bytes())
    case = NetworkResearchCase.model_validate_json((args.matched_case / "case.json").read_bytes())
    study = case.fleet_profile
    domain = UnifiedDomain.model_validate(document["domain"])
    initial = MultiDeviceState.model_validate(document["initial"])
    if args.fix_storage_from_plan and domain.finite_backup is None:
        parser.error("fixed storage requires the original finite backup commands")
    fixed_commands = (
        domain.finite_backup.commands
        if args.fix_storage_from_plan and domain.finite_backup is not None
        else None
    )
    if (
        document["frozen_revision"] != request["expected_revision"]
        or initial.storage_energy_mwh != context["initial_storage_mwh"]
        or context["minutes"] != [0, len(domain.forecasts)]
        or case.device_command_events
        or len(case.network.regions) != 1
        or study is None
    ):
        raise ValueError("joint planning requires the original matched forecast and opening state")
    region = case.network.regions[0]
    policy = SecondInputPolicy(
        step_seconds=request["request"]["sample_step_seconds"], **request["request"]["disturbance"]
    )
    observed = None
    if args.observed_availability:
        energy_events = profile_energy_events(study, region.id, case.storage_energy_events)
        profile = FleetProfile(
            study,
            region,
            request["expected_revision"],
            None,
            case.execution_events,
            energy_events,
        )
        _, ports, _ = prepare_interval_profile(study, region, energy_events=energy_events)
        if ports.domain.network != domain.network:
            raise ValueError("recorded availability requires the original network")
        published = display_forecast(profile, domain.network.buses)
        renewable = {device.id: device.available_mw for device in ports.inputs.renewables}

        def external(minute: int) -> ExternalCycle:
            return generate_external_cycle(
                published,
                domain.devices,
                domain.network.buses,
                minute,
                policy=policy,
                availability_by_id=renewable,
                execution_events=case.execution_events,
                hold_baseline=True,
                record_closing_load=True,
            )

        observed = observed_minute_inputs(
            external,
            domain,
            measure_load=args.observed_load,
            enforce_left_grid=args.observed_affine_left_grid,
        )
    candidate = plan_joint_feeder_power(
        domain,
        initial,
        context["terminal_storage_mwh"],
        sample_seconds=policy.step_seconds,
        storage_margin_mwh=args.storage_margin_mwh,
        receiving_margin_mw=args.receiving_margin_mw,
        solver_seconds=args.solver_seconds,
        observed=observed,
        allow_capability_drop_at_switch=args.allow_capability_drop_at_switch,
        exact_capability_clipping=args.exact_capability_clipping,
        fix_clipping_modes=args.fix_clipping_modes,
        clip_only_at_held_boundary_minutes=study.step_minutes
        if args.clip_only_at_held_boundaries
        else None,
        aggregate_renewable_ramp=args.aggregate_renewable_ramp,
        fixed_storage_commands=fixed_commands,
        minimize_bill=bool(args.minimize_bill),
        feeder_purchase_limits_mwh=purchase_limits,
    )
    output = {
        "scope": "forecast_active_power_candidate"
        if observed is None
        and not args.allow_capability_drop_at_switch
        and not args.aggregate_renewable_ramp
        else "retrospective_active_power_screen",
        "region": region.id.upper(),
        "plan_sha256": sha256(raw).hexdigest(),
        "context_sha256": sha256(context_raw).hexdigest(),
        "baseline_result_sha256": context["archive_run_sha256"],
        "code_sha256": code_sha256,
        "experiment_sha256": experiment_sha256,
        "sample_seconds": policy.step_seconds,
        "solver": {
            "implementation": "SciPy HiGHS",
            "scipy_version": version("scipy"),
            "time_limit_seconds_per_solve": args.solver_seconds,
            "mip_relative_gap": FEEDER_ACTIVE_MIP_RELATIVE_GAP,
            "capacity_bound_roundoff_mw": FEEDER_CAPACITY_BOUND_ROUNDOFF_MW,
            "clipping_mode_comparison_mw": FEEDER_CLIPPING_MODE_COMPARISON_MW,
        },
        "storage_margin_mwh": args.storage_margin_mwh,
        "receiving_margin_mw": args.receiving_margin_mw,
        "allow_capability_drop_at_switch": args.allow_capability_drop_at_switch,
        "exact_capability_clipping": args.exact_capability_clipping,
        "fix_clipping_modes": args.fix_clipping_modes,
        "clip_only_at_held_boundary_minutes": study.step_minutes
        if args.clip_only_at_held_boundaries
        else None,
        "observed_load": args.observed_load,
        "observed_affine_left_grid": args.observed_affine_left_grid,
        "aggregate_renewable_ramp": args.aggregate_renewable_ramp,
        "fix_storage_from_plan": args.fix_storage_from_plan,
        "objective": "frozen_purchase_and_throughput_cost"
        if args.minimize_bill
        else "purchase_mwh",
        **({"feeder_purchase_limits_mwh": purchase_limits} if purchase_limits else {}),
        "relaxed_storage_slot_minutes": study.step_minutes,
        "fixed_storage_bounds": {
            "firm_flexible_storage": {
                "relaxed_storage_slot_minutes": 1,
                "relaxed_storage_schedule": {
                    key: asdict(value)
                    for row in candidate.values()
                    for key, value in row.storage.items()
                },
            },
        },
        "estimated_lossless_purchase_mwh": fsum(
            value for row in candidate.values() for value in row.purchase_mwh
        ),
        "estimated_lossless_purchase_cost_cny": fsum(
            value * price
            for row in candidate.values()
            for value, price in zip(
                row.purchase_mwh, domain.economic_prices_cny_per_mwh, strict=True
            )
        )
        if domain.economic_rates is not None
        else None,
        "branches": {key: asdict(value) for key, value in candidate.items()},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump([output], stream, indent=2, allow_nan=False)
    print(output["estimated_lossless_purchase_mwh"], flush=True)


if __name__ == "__main__":
    main()
