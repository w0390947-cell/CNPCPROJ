"""Admit a forecast storage schedule through the existing finite AC checks."""

from collections.abc import Callable, Mapping
from dataclasses import replace

from oilfield_energy.modules.control.api import track_storage_active_endpoints
from oilfield_energy.modules.dispatch.contracts import (
    FeederActiveHorizon,
    FeederActivePlan,
    FeederActiveSettings,
    LinearDispatchInput,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)

from .contracts_renewable_forecast import RENEWABLE_FEEDER_RECEIVING_RESERVE_MW
from .contracts_unified import FiniteBackupPurchaseComparison, UnifiedDomain
from .feeder_active_planning import prepare_feeder_active_horizon
from .feeder_backup_refinement import FeederRedispatchSolver, refine_feeder_backup
from .feeder_receiving_reserve import (
    anticipated_incomer_floors,
    load_switch_incomer_floors,
)
from .finite_backup import certified_finite_purchase
from .linear_finite_dispatch import build_linear_finite_backup
from .paired_purchase import certified_window_purchase_change

_RECOVERY_MINUTES = 5
_STORAGE_PLANNING_MARGINS_MWH = (0.03, 0.005)
_PREFERRED_HEADROOM_SCALE = 0.22
_NOMINAL_POWER_FACTOR = 0.90
_FEEDER_SOLVER_SECONDS = 120.0

FeederActiveSolver = Callable[
    [FeederActiveHorizon, MultiDeviceState, Mapping[str, float], FeederActiveSettings],
    dict[int, FeederActivePlan],
]


def _certify_candidate_purchase(
    candidate: UnifiedDomain,
    horizon: FeederActiveHorizon,
    initial: MultiDeviceState,
    reference: PowerInterval,
    solve_redispatch: FeederRedispatchSolver | None,
) -> tuple[UnifiedDomain, PowerInterval]:
    box = point_box(initial)
    if solve_redispatch is not None:
        refined = refine_feeder_backup(candidate, horizon, initial, solve_redispatch)
        if refined is not candidate:
            try:
                purchase = certified_finite_purchase(refined, box)
            except ValueError:
                pass
            else:
                if purchase.high < reference.low:
                    return refined, purchase
    return candidate, certified_finite_purchase(candidate, box)


def prefer_feeder_active_backup(
    domain: UnifiedDomain,
    initial: MultiDeviceState,
    terminal_mwh: Mapping[str, float],
    solve_active: FeederActiveSolver,
    solve_linear: Callable[[LinearDispatchInput], TubeCommand],
    *,
    solve_redispatch: FeederRedispatchSolver | None = None,
) -> UnifiedDomain:
    """Compare fully certified storage candidates on their common forecast."""
    backup = domain.finite_backup
    if (
        backup is None
        or not backup.required_receiving_branches
        or not terminal_mwh
        or not isinstance(domain.devices, MultiDeviceModel)
        or len(domain.forecasts) <= _RECOVERY_MINUTES
        or set(terminal_mwh)
        != {device.resource_id for device in domain.devices.storages}
    ):
        return domain
    box = point_box(initial)
    reference = certified_finite_purchase(domain, box)
    if reference.low <= 0.0:
        return domain
    horizon = prepare_feeder_active_horizon(domain)
    selected = domain
    attempted_commands: set[tuple[tuple[str, tuple[float, ...]], ...]] = set()
    failures: list[ValueError] = []
    checked = False
    for inventory_margin in _STORAGE_PLANNING_MARGINS_MWH:
        try:
            storage_commands = _track_active_schedule(horizon, initial, terminal_mwh, solve_active, inventory_margin)
            key = tuple(sorted(storage_commands.items()))
            if key in attempted_commands:
                continue
            attempted_commands.add(key)
            candidate, purchase = _certify_active_storage_candidate(
                domain, horizon, initial, reference, storage_commands, solve_linear, solve_redispatch,
            )
            checked = True
            if purchase.high >= reference.low:
                continue
            backup = candidate.finite_backup
            assert backup is not None
            if selected is not domain:
                prior = selected.finite_backup
                assert prior is not None
                if prior.commands == backup.commands:
                    continue
                if certified_window_purchase_change(selected, box, 0, backup.commands).high >= 0:
                    continue
        except ValueError as exc:
            failures.append(exc)
            continue
        selected = candidate.model_copy(update={
            "finite_backup": backup.model_copy(update={
                "purchase_comparison": FiniteBackupPurchaseComparison(reference_mwh=reference, selected_mwh=purchase),
            }),
        })
    if not checked and failures:
        raise failures[0]
    return selected


def _track_active_schedule(
    horizon: FeederActiveHorizon,
    initial: MultiDeviceState,
    terminal_mwh: Mapping[str, float],
    solve_active: FeederActiveSolver,
    inventory_margin: float,
) -> Mapping[str, tuple[float, ...]]:
    plan = solve_active(
        horizon,
        initial,
        terminal_mwh,
        FeederActiveSettings(
            sample_seconds=1,
            storage_margin_mwh=inventory_margin,
            receiving_margin_mw=RENEWABLE_FEEDER_RECEIVING_RESERVE_MW,
            solver_seconds=_FEEDER_SOLVER_SECONDS,
            clipping="fixed_switch_clip",
        ),
    )
    endpoints = {
        key: values
        for feeder in plan.values()
        for key, values in feeder.storage_endpoint_mw.items()
    }
    tracked = track_storage_active_endpoints(
        horizon.devices,
        initial,
        endpoints,
        terminal_mwh,
        _RECOVERY_MINUTES,
    )
    if tracked.commands_mw is None:
        failure = tracked.failure
        assert failure is not None
        raise ValueError(
            f"feeder storage tracking failed at minute {failure.minute}: {failure.reason}"
        )
    return tracked.commands_mw


def _certify_active_storage_candidate(
    domain: UnifiedDomain,
    horizon: FeederActiveHorizon,
    initial: MultiDeviceState,
    reference: PowerInterval,
    storage_commands: Mapping[str, tuple[float, ...]],
    solve_linear: Callable[[LinearDispatchInput], TubeCommand],
    solve_redispatch: FeederRedispatchSolver | None,
) -> tuple[UnifiedDomain, PowerInterval]:
    backup = domain.finite_backup
    assert backup is not None
    scope = backup.required_receiving_branches
    base_margin = (
        backup.receiving_planning_margin_mw or RENEWABLE_FEEDER_RECEIVING_RESERVE_MW
    )

    def solve(inputs: LinearDispatchInput) -> TubeCommand:
        if not domain.network.enforce_power_factor:
            inputs = replace(
                inputs,
                network=replace(
                    inputs.network, power_factor_minimum=_NOMINAL_POWER_FACTOR
                ),
            )
        return solve_linear(inputs)

    # The joint storage trajectory can be feasible with the normal planning
    # margin even if the initial reference required a wider one.
    margins = tuple(sorted({
        min(base_margin, RENEWABLE_FEEDER_RECEIVING_RESERVE_MW), base_margin,
    }))
    for margin in margins:
        floors = tuple((branch, margin) for branch in scope)
        try:
            candidate = build_linear_finite_backup(
                domain,
                initial,
                backup.checkpoints,
                solve,
                storage_active_commands_mw=storage_commands,
                preferred_headroom_scale=_PREFERRED_HEADROOM_SCALE,
                certified_receiving_floors=anticipated_incomer_floors(
                    domain,
                    initial,
                    storage_commands,
                    floors,
                    0.0,
                    load_switch_floors=load_switch_incomer_floors(domain, floors),
                    device_braking=True,
                    include_load_uncertainty=True,
                ),
            )
            selected = candidate.finite_backup
            assert selected is not None
            candidate = candidate.model_copy(update={
                "finite_backup": selected.model_copy(update={
                    "required_receiving_branches": scope,
                    "receiving_planning_margin_mw": margin,
                }),
            })
            candidate, purchase = _certify_candidate_purchase(
                candidate, horizon, initial, reference, solve_redispatch,
            )
        except ValueError:
            if margin == base_margin:
                raise
            continue
        if purchase.high < reference.low or margin == base_margin:
            return candidate, purchase
    raise AssertionError("receiving margin trials must include the reference margin")
