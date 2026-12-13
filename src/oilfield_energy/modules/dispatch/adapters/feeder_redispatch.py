"""HiGHS active-power redispatch on a retained feeder plan window."""

from fractions import Fraction
from math import fsum, isfinite

from oilfield_energy.kernel.enclosures import lower, sqrt_bounds, upper
from oilfield_energy.modules.resources.api import (
    active_settling_resolution,
    device_response,
    linear_storage_energy,
    linear_storage_extrema,
    propagate_device_command,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    StorageEnergyParameters,
    TubeCommand,
    TubeResource,
)

from ..application_feeder_redispatch import matches_feeder_redispatch_reference
from ..contracts_feeder_redispatch import FeederRedispatchWindow
from .highs_model import HighsLinearModel

_UNCHANGED_COMMAND_ROUNDOFF_MW = 1e-12
_CANDIDATE_RAMP_FRACTION = 0.98
_CAPABILITY_RESERVE_MW = 1e-6
_INVENTORY_RESERVE_MWH = 1e-6
_KW_PER_MW = 1_000.0
_KWH_PER_MWH = 1_000.0


def _active_rating_at_q(resource: TubeResource, q_mvar: float) -> float:
    squared = Fraction(resource.s_mva) ** 2 - Fraction(q_mvar) ** 2
    return lower(sqrt_bounds(max(Fraction(0), squared))[0])


def _active_floor_at_q(resource: TubeResource, q_mvar: float) -> float:
    if resource.q_over_p:
        return max(
            resource.p.low, upper(abs(Fraction(q_mvar)) / Fraction(resource.q_over_p))
        )
    return max(resource.p.low, -_active_rating_at_q(resource, q_mvar))


def _constrain_storage_energy(
    lp: HighsLinearModel,
    window: FeederRedispatchWindow,
    reference: tuple[MultiDeviceState, ...],
    endpoints: dict[tuple[int, int], int],
) -> None:
    model = window.installed
    if not isinstance(model, MultiDeviceModel):
        raise ValueError("joint redispatch requires identified storage devices")
    indices = {device.resource_id: i for i, device in enumerate(model.resources)}
    for store in model.storages:
        key = store.resource_id
        i = indices[key]
        deadlines = tuple(
            row for row in window.energy_checkpoints if row.storage_id == key
        )
        energy: list[int] = []
        for k, state in enumerate(reference):
            power = state.p_mw[i]
            axis = endpoints[i, k]
            if power >= 0:
                lp.lb[axis] = max(lp.lb[axis], -power)
            if power <= 0:
                lp.ub[axis] = min(lp.ub[axis], -power)
            lower_energy, upper_energy = store.energy_mwh.low, store.energy_mwh.high
            for row in deadlines:
                if row.minute == k:
                    lower_energy = max(lower_energy, row.low_mwh)
                    upper_energy = min(upper_energy, row.high_mwh)
            base = state.storage_energy_mwh[key]
            lo, hi = lower_energy - base, upper_energy - base
            if k in (0, len(reference) - 1):
                if not lo <= 0 <= hi:
                    raise ValueError(
                        "reference boundary violates a protected inventory target"
                    )
                lo = hi = 0.0
            else:
                # Add certificate headroom without excluding an already valid reference.
                lo = max(lo, min(0.0, lo + _INVENTORY_RESERVE_MWH))
                hi = min(hi, max(0.0, hi - _INVENTORY_RESERVE_MWH))
            # The solver's absolute feasibility tolerance is applied in kWh.
            energy.append(
                lp.var(
                    f"{i}_{k}_storage_inventory_change_kwh",
                    lo * _KWH_PER_MWH,
                    hi * _KWH_PER_MWH,
                )
            )
        law = StorageEnergyParameters(
            model.step_minutes, store.eta_charge, store.eta_discharge
        )
        for k, (before, after) in enumerate(
            zip(reference[:-1], reference[1:], strict=True)
        ):
            x, y = endpoints[i, k], endpoints[i, k + 1]
            a, b = Fraction(before.p_mw[i]), Fraction(after.p_mw[i])
            terms = {energy[k + 1]: 1.0, energy[k]: -1.0}
            if a * b < 0:
                # A fixed crossing has the reference energy swing at every substep.
                lp.lb[x] = lp.ub[x] = lp.lb[y] = lp.ub[y] = 0
                lo, hi = linear_storage_extrema(a, b, law)
                base = Fraction(before.storage_energy_mwh[key])
                minimum = upper(Fraction(store.energy_mwh.low) - base - lo)
                maximum = lower(Fraction(store.energy_mwh.high) - base - hi)
                lower_change = max(minimum, min(0.0, minimum + _INVENTORY_RESERVE_MWH))
                upper_change = min(maximum, max(0.0, maximum - _INVENTORY_RESERVE_MWH))
                lp.lb[energy[k]] = max(lp.lb[energy[k]], lower_change * _KWH_PER_MWH)
                lp.ub[energy[k]] = min(lp.ub[energy[k]], upper_change * _KWH_PER_MWH)
            else:
                sign = Fraction(-1 if min(a, b) < 0 else 1)
                weight_mwh_per_mw = float(
                    linear_storage_energy(sign, sign, law) / (2 * sign)
                )
                terms[x] = terms[y] = -weight_mwh_per_mw * _KWH_PER_MWH
            lp.constraint(terms, 0, 0, name="storage_inventory_change_kwh")


def solve_feeder_redispatch(
    window: FeederRedispatchWindow,
    *,
    receiving_margin_mw: float,
    solver_seconds: float,
    allow_redistribution: bool = False,
    allow_storage_redistribution: bool = False,
) -> tuple[tuple[TubeCommand, ...], float]:
    """Redispatch active power with fixed Q and matched boundary states.

    Feeder limits use the published load floors and a nonnegative lossless
    receiving margin at both minute ends. Where the reference has less than
    this margin, require zero additional injection. Return commands and the
    estimated purchase reduction in MWh. A redistribution can decrease
    individual units, and storage can move energy within its existing signs.
    Verify any candidate with AC separately.
    """
    commands, reference = window.commands, window.reference
    models = window.boundary_models
    if (
        not commands
        or len(reference) != len(commands) + 1
        or len(models) != len(reference)
        or len(window.loads) != len(commands)
        or window.installed.step_minutes != 1
        or not isfinite(receiving_margin_mw)
        or receiving_margin_mw < 0
        or not 0 < solver_seconds < float("inf")
    ):
        raise ValueError(
            "redispatch requires a held reference window and valid settings"
        )
    topology = window.topology
    positions = tuple(
        topology.buses.index(resource.bus) for resource in window.installed.resources
    )
    axes = tuple(
        i
        for i, resource in enumerate(window.installed.resources)
        if resource.kind in ("wind", "pv")
        or (allow_storage_redistribution and resource.kind == "storage")
    )
    feeders = tuple(
        (
            frozenset(topology.buses[i] for i in buses),
            tuple(j for j, position in enumerate(positions) if position in buses),
        )
        for _, buses in topology.receiving_feeders
    )
    lp = HighsLinearModel()
    endpoints: dict[tuple[int, int], int] = {}
    for i in axes:
        for k, state in enumerate(reference):
            current = models[k].resources[i]
            decrease = allowance = 0.0
            if 0 < k < len(commands):
                preceding = models[k - 1].resources[i]
                path_q = max(abs(row.q_mvar[i]) for row in reference[k - 1 : k + 2])
                allowance = (
                    min(
                        current.p.high,
                        preceding.p.high,
                        preceding.endpoint_p_max_mw
                        if preceding.endpoint_p_max_mw is not None
                        else current.p.high,
                        _active_rating_at_q(current, path_q),
                    )
                    - state.p_mw[i]
                    - _CAPABILITY_RESERVE_MW
                )
                if allow_redistribution or current.kind == "storage":
                    decrease = min(
                        0.0,
                        max(
                            _active_floor_at_q(current, path_q),
                            _active_floor_at_q(preceding, path_q),
                        )
                        + _CAPABILITY_RESERVE_MW
                        - state.p_mw[i],
                    )
            endpoints[i, k] = lp.var(
                f"{i}_{k}_active_change",
                decrease,
                max(0.0, allowance),
                objective=-1 / 60,
            )

    if allow_storage_redistribution:
        identified = tuple(
            row for row in reference if isinstance(row, MultiDeviceState)
        )
        if len(identified) != len(reference):
            raise ValueError(
                "joint redispatch requires storage inventory at every boundary"
            )
        _constrain_storage_energy(lp, window, identified, endpoints)

    for k, command in enumerate(commands):
        before, after = reference[k : k + 2]
        model = models[k]
        for i in axes:
            resource = model.resources[i]
            x, y = endpoints[i, k], endpoints[i, k + 1]
            movement = after.p_mw[i] - before.p_mw[i]
            radius = _CANDIDATE_RAMP_FRACTION * resource.ramp_p_mw
            # A reference transition already near its limit keeps both endpoint powers.
            if abs(movement) > radius:
                lp.lb[x] = lp.ub[x] = lp.lb[y] = lp.ub[y] = 0
                continue
            lp.constraint({y: 1, x: -1}, -radius - movement, radius - movement)
            retained = 1 - resource.alpha_p
            actual_offset = after.p_mw[i] - retained * before.p_mw[i]
            command_high = min(
                resource.p.high, _active_rating_at_q(resource, command.q_mvar[i])
            )
            command_low = _active_floor_at_q(resource, command.q_mvar[i])
            low_delta = (
                resource.alpha_p * (command_low + _CAPABILITY_RESERVE_MW)
                - actual_offset
            )
            high_delta = (
                resource.alpha_p * (command_high - _CAPABILITY_RESERVE_MW)
                - actual_offset
            )
            # Scale the feasibility tolerance near rated power without changing the physical cap.
            lp.constraint(
                {y: _KW_PER_MW, x: -retained * _KW_PER_MW},
                min(0.0, low_delta) * _KW_PER_MW,
                max(0.0, high_delta) * _KW_PER_MW,
            )
        for buses, devices in feeders:
            floor = fsum(row.lower_mw for row in window.loads[k] if row.bus in buses)
            for endpoint, state in ((k, before), (k + 1, after)):
                spare = (
                    floor - fsum(state.p_mw[i] for i in devices) - receiving_margin_mw
                )
                lp.constraint(
                    {endpoints[i, endpoint]: 1 for i in devices if i in axes},
                    ub=max(0.0, spare),
                )
    result = lp.solve(time_limit_seconds=solver_seconds)
    if not result.success or result.x is None:
        raise ValueError(f"renewable redispatch LP failed: {result.message}")
    values = result.x
    state = reference[0]
    candidate: list[TubeCommand] = []
    for k, command in enumerate(commands):
        model = models[k]
        powers = list(command.p_mw)
        for i in axes:
            goal = reference[k + 1].p_mw[i] + float(values[endpoints[i, k + 1]])
            if (
                abs(goal - reference[k + 1].p_mw[i]) <= _UNCHANGED_COMMAND_ROUNDOFF_MW
                and abs(state.p_mw[i] - reference[k].p_mw[i])
                <= _UNCHANGED_COMMAND_ROUNDOFF_MW
            ):
                continue
            resource = model.resources[i]
            opened, target = Fraction(state.p_mw[i]), Fraction(goal)
            alpha = resource.alpha_p
            resolution = active_settling_resolution(model, resource)
            if device_response(opened, goal, alpha, resolution) != target:
                goal = float(opened + (target - opened) / Fraction(alpha))
            command_low = _active_floor_at_q(resource, command.q_mvar[i])
            command_high = min(
                resource.p.high, _active_rating_at_q(resource, command.q_mvar[i])
            )
            powers[i] = min(command_high, max(command_low, goal))
        proposed = TubeCommand(p_mw=tuple(powers), q_mvar=command.q_mvar)
        state = propagate_device_command(model, state, proposed)
        candidate.append(proposed)
    expected = reference[-1]
    if not matches_feeder_redispatch_reference(state, expected):
        p_error = max(
            abs(a - b) for a, b in zip(state.p_mw, expected.p_mw, strict=True)
        )
        q_error = max(
            abs(a - b) for a, b in zip(state.q_mvar, expected.q_mvar, strict=True)
        )
        energy_error = (
            max(
                (
                    abs(state.storage_energy_mwh[key] - value)
                    for key, value in expected.storage_energy_mwh.items()
                ),
                default=0.0,
            )
            if isinstance(state, MultiDeviceState)
            and isinstance(expected, MultiDeviceState)
            else None
        )
        raise ValueError(
            f"redispatch cannot recover reference terminal state: P {p_error:.6g} MW, "
            f"Q {q_error:.6g} Mvar, storage energy {energy_error} MWh"
        )
    return tuple(candidate), -result.fun
