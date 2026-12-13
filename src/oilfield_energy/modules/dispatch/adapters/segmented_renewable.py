"""HiGHS screening adapter for a fixed roster of renewable holds."""

from dataclasses import dataclass
from fractions import Fraction
from math import fsum, ulp
from time import perf_counter

from oilfield_energy.modules.resources.api import (
    active_power_limits_at_q,
    build_renewable_segment_commands,
    held_command_for_endpoint,
    subcycle_response_factor,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
)

from ..contracts_renewable import (
    RenewableLossFloor,
    RenewablePlanningRequest,
    SegmentedRenewableCorrection,
)
from .highs_model import HighsLinearModel

_REPRESENTATION_RESERVE_MW = 2e-7
_LINEAR_SOLVE_LIMIT_SECONDS = 2.0
_CORRECTION_FRACTIONS = (0.999, 0.5, 0.25, 0.125)


@dataclass(frozen=True)
class SegmentLimits:
    command_low_mw: float
    command_high_mw: float
    reference_command_mw: float
    alpha: float
    ramp_mw: float
    reference_movement_mw: float


def _segment_limits(
    installed: MultiDeviceModel,
    axis: int,
    start: int,
    stop: int,
    states: tuple[MultiDeviceState, ...],
    availability: tuple[tuple[float, ...], ...],
    first_second: int,
    firm: bool,
) -> SegmentLimits:
    before, after = states[start], states[stop]
    device = installed.resources[axis]
    duration = stop - start
    alpha = subcycle_response_factor(device.alpha_p, duration)
    q = held_command_for_endpoint(
        before.q_mvar[axis],
        after.q_mvar[axis],
        subcycle_response_factor(installed.alpha_q, duration),
        installed.settling_resolution,
    )
    low, high = active_power_limits_at_q(device, q)
    if firm:
        high = min(
            high,
            *(
                r[axis]
                for r in availability[start - first_second : stop - first_second + 1]
            ),
        )
    movement = after.p_mw[axis] - before.p_mw[axis]
    command = before.p_mw[axis] + movement / alpha
    return SegmentLimits(
        low, high, command, alpha, device.ramp_p_mw if duration == 60 else device.ramp_p_mw * duration / 60, movement
    )


def _loss_bounds_at_seconds(
    loss_floor: RenewableLossFloor,
    states: tuple[MultiDeviceState, ...],
    bus_positions: tuple[int, ...],
    renewable_caps_mw: dict[int, Fraction],
    load_p_lower_mw: tuple[tuple[float, ...], ...],
    load_q_lower_mvar: tuple[tuple[float, ...], ...],
    forecast_addition_upper_mw: dict[int, tuple[Fraction, ...]] | None,
) -> tuple[tuple[float, ...], ...]:
    """Use one common loss floor on each affine second and both its endpoints."""
    demands: list[tuple[list[Fraction], list[Fraction]]] = []
    for position, (state, p, q) in enumerate(
        zip(states, load_p_lower_mw, load_q_lower_mvar, strict=True)
    ):
        net_p, net_q = list(map(Fraction, p)), list(map(Fraction, q))
        for axis, bus in enumerate(bus_positions):
            p_upper = Fraction(state.p_mw[axis])
            if forecast_addition_upper_mw is not None:
                if axis in forecast_addition_upper_mw:
                    p_upper += forecast_addition_upper_mw[axis][position]
            elif axis in renewable_caps_mw:
                p_upper = max(p_upper, renewable_caps_mw[axis])
            net_p[bus] -= p_upper
            net_q[bus] -= Fraction(state.q_mvar[axis])
        demands.append((net_p, net_q))
    bounds = tuple(
        loss_floor(
            tuple(min(a, b) for a, b in zip(left_p, right_p, strict=True)),
            tuple(min(a, b) for a, b in zip(left_q, right_q, strict=True)),
        )
        for (left_p, left_q), (right_p, right_q) in zip(
            demands[:-1], demands[1:], strict=True
        )
    )
    return (
        bounds[0],
        *(
            tuple(min(a, b) for a, b in zip(left, right, strict=True))
            for left, right in zip(bounds[:-1], bounds[1:], strict=True)
        ),
        bounds[-1],
    )


def _retained_violation(
    program: HighsLinearModel,
    variables: dict[int, tuple[int, ...]],
    prior: dict[int, tuple[float, ...]],
) -> tuple[str, float]:
    """Find the largest row or variable violation of the retained recovery path."""
    values = [0.0] * len(program.names)
    for axis, knots in prior.items():
        for column, addition in zip(variables[axis], knots, strict=True):
            values[column] = addition
    name, largest = "none", 0.0
    for key, lo, hi, value in zip(
        program.names, program.lb, program.ub, values, strict=True
    ):
        violation = max(lo - value, value - hi)
        if violation > largest:
            name, largest = key, violation
    for key, row, lo, hi in zip(
        program.row_names, program.rows, program.row_lb, program.row_ub, strict=True
    ):
        value = fsum(
            coefficient * values[column] for column, coefficient in row.items()
        )
        violation = max(lo - value, value - hi)
        if violation > largest:
            name, largest = key, violation
    return name, largest


def solve_segmented_renewable(
    request: RenewablePlanningRequest,
) -> SegmentedRenewableCorrection | None:
    """Screen commands while fixing already executed knots and delegating their admission."""
    network, installed, reference = (
        request.topology,
        request.installed,
        request.reference,
    )
    available_lower_mw, load_lower_mw = (
        request.available_lower_mw,
        request.load_lower_mw,
    )
    seconds, receiving_margin_mw = request.seconds, request.receiving_margin_mw
    use_firm_command_limit, allow_redistribution = (
        request.use_firm_command_limit,
        request.allow_redistribution,
    )
    replan_second, incumbent = request.replan_second, request.incumbent
    load_q_lower_mvar, loss_cap_limit = (
        request.load_q_lower_mvar,
        request.loss_cap_limit,
    )
    certify_enclosure, reserve_device_roster = (
        request.certify_enclosure,
        request.reserve_device_roster,
    )
    loss_floor = request.loss_floor
    if isinstance(reference, MultiDevicePathTrace):
        if reference.step_seconds != 1:
            raise ValueError(
                "segmented renewable correction requires a one-second grid"
            )
        states = tuple(sample.state for sample in reference.samples)
    else:
        states = reference
    duration = len(states) - 1
    if (
        duration < 60
        or duration % 60
        or len(seconds) < 3
        or seconds[0] < 0
        or seconds[-1] != duration
        or any(boundary not in seconds for boundary in range(60, duration, 60))
        or any(a >= b for a, b in zip(seconds[:-1], seconds[1:], strict=True))
        or len(available_lower_mw) != duration + 1 - seconds[0]
        or len(load_lower_mw) != len(available_lower_mw)
        or any(len(row) != len(installed.resources) for row in available_lower_mw)
        or any(len(row) != len(network.buses) for row in load_lower_mw)
        or not 0 <= receiving_margin_mw < float("inf")
        or replan_second is not None
        and replan_second not in seconds[:-1]
        or incumbent is not None
        and (replan_second is None or incumbent.seconds != seconds)
        or (load_q_lower_mvar is not None and loss_floor is None)
        or loss_cap_limit == "forecast"
        and load_q_lower_mvar is None
        or load_q_lower_mvar is not None
        and (
            len(load_q_lower_mvar) != len(load_lower_mw)
            or any(len(row) != len(network.buses) for row in load_q_lower_mvar)
        )
    ):
        raise ValueError(
            "segmented renewable correction requires matched one-second envelopes"
        )
    fixed_through = 0 if replan_second is None else seconds.index(replan_second)
    prior = (
        dict(
            zip(
                incumbent.axes,
                zip(*incumbent.additions_at_knots_mw, strict=True),
                strict=True,
            )
        )
        if incumbent is not None
        else {}
    )
    prior_commands = (
        dict(
            zip(
                incumbent.axes,
                zip(*(cmd.p_mw for cmd in incumbent.commands), strict=True),
                strict=True,
            )
        )
        if incumbent is not None
        else {}
    )
    zero = (0.0,) * len(seconds)
    program = HighsLinearModel()
    variables: dict[int, tuple[int, ...]] = {}
    command_caps: dict[int, tuple[SegmentLimits, ...]] = {}
    headrooms: dict[int, tuple[tuple[float, float], ...]] = {}
    segment_ends = tuple(zip(seconds[:-1], seconds[1:], strict=True))
    bus_positions = tuple(
        network.buses.index(device.bus) for device in installed.resources
    )
    for axis, device in enumerate(installed.resources):
        if (
            device.kind not in ("wind", "pv")
            or bus_positions[axis] == network.slack
            or (reserve_device_roster and incumbent is not None and axis not in prior)
        ):
            continue
        limits = tuple(
            _segment_limits(
                installed,
                axis,
                lo,
                hi,
                states,
                available_lower_mw,
                seconds[0],
                use_firm_command_limit,
            )
            for lo, hi in segment_ends
        )
        if any(
            not lim.command_low_mw <= lim.reference_command_mw <= lim.command_high_mw
            or abs(lim.reference_movement_mw) > lim.ramp_mw
            for lim in limits
        ):
            continue
        room: list[tuple[float, float]] = []
        for k, state in enumerate(states[seconds[0] :]):
            p, q = state.p_mw[axis], state.q_mvar[axis]
            low, high = active_power_limits_at_q(device, q)
            room.append(
                (
                    min(0.0, low - p + _REPRESENTATION_RESERVE_MW)
                    if allow_redistribution
                    else 0.0,
                    max(
                        0.0,
                        min(available_lower_mw[k][axis], high)
                        - p
                        - _REPRESENTATION_RESERVE_MW,
                    ),
                )
            )
        may_respond_later = reserve_device_roster and (
            axis in prior or any(row[axis] > 0.0 for row in available_lower_mw)
        )
        if not may_respond_later and all(low == high for low, high in room[1:-1]):
            continue
        fixed = prior.get(axis, zero)
        retained_commands = prior_commands.get(axis)
        candidate: list[int] = []
        for k, second in enumerate(seconds):
            bounds = room[second - seconds[0]]
            if k <= fixed_through or k == len(seconds) - 1:
                bounds = (fixed[k], fixed[k])
            weight = (
                -(seconds[k + 1] - seconds[k - 1]) / 7200
                if 0 < k < len(seconds) - 1
                else 0
            )
            candidate.append(
                program.var(f"active_change:{axis}:{second}", *bounds, objective=weight)
            )
        variables[axis] = tuple(candidate)
        command_caps[axis] = limits
        headrooms[axis] = tuple(room)
        for k, (left, right, lim) in enumerate(
            zip(candidate[:-1], candidate[1:], limits, strict=True)
        ):
            if k < fixed_through:
                continue
            left_coefficient = lim.alpha - 1
            command_low = lim.alpha * (lim.command_low_mw - lim.reference_command_mw)
            command_high = lim.alpha * (lim.command_high_mw - lim.reference_command_mw)
            if retained_commands is not None and (
                lim.command_low_mw <= retained_commands[k] <= lim.command_high_mw
            ):
                # Preserve an already checked command in the affine screening row.
                # Reconstructed commands still have to meet their original limits.
                witness = fsum((left_coefficient * fixed[k], fixed[k + 1]))
                if (
                    command_low - _REPRESENTATION_RESERVE_MW
                    <= witness
                    <= command_high + _REPRESENTATION_RESERVE_MW
                ):
                    command_low = min(command_low, witness)
                    command_high = max(command_high, witness)
            program.constraint(
                {left: left_coefficient, right: 1},
                command_low,
                command_high,
                name="command",
            )
            motion_low = -lim.ramp_mw - lim.reference_movement_mw
            motion_high = lim.ramp_mw - lim.reference_movement_mw
            # Reserve room for solver residual and outward device-path rounding.
            # Zero correction remains admissible when the retained path uses its full ramp.
            motion_low = min(0.0, motion_low + _REPRESENTATION_RESERVE_MW)
            motion_high = max(0.0, motion_high - _REPRESENTATION_RESERVE_MW)
            program.constraint(
                {left: -1, right: 1},
                motion_low,
                motion_high,
                name="ramp",
            )
    if not set(prior).issubset(variables):
        return incumbent
    if not variables:
        return None

    roots = tuple(
        (j, buses, tuple(i for i, bus in enumerate(bus_positions) if bus in buses))
        for j, buses in network.receiving_feeders
    )
    loss_start = seconds[fixed_through] - seconds[0]
    forecast_addition_upper = None
    if load_q_lower_mvar is not None and loss_cap_limit == "forecast":
        reserve = Fraction(_REPRESENTATION_RESERVE_MW)
        forecast_addition_upper = {
            axis: (
                # The accepted prefix can use a different bound at its pinned knot.
                Fraction(max(0.0, prior.get(axis, zero)[fixed_through])) + reserve,
                *(Fraction(high) + reserve for _, high in rows[loss_start + 1 : -1]),
                Fraction(0),
            )
            for axis, rows in headrooms.items()
        }
    loss_bounds = (
        _loss_bounds_at_seconds(
            loss_floor,
            states[seconds[fixed_through] :],
            bus_positions,
            {
                i: Fraction(resource.p.high) + Fraction(_REPRESENTATION_RESERVE_MW)
                for i, resource in enumerate(installed.resources)
                if resource.kind in ("wind", "pv")
            },
            load_lower_mw[loss_start:],
            load_q_lower_mvar[loss_start:],
            forecast_addition_upper,
        )
        if load_q_lower_mvar is not None and loss_floor is not None
        else None
    )
    for k, (lo, hi) in enumerate(segment_ends[fixed_through:], start=fixed_through):
        # The executed prefix and the observed boundary are already pinned.
        # Independent AC replay checks them alongside the newly planned suffix.
        first_second = lo + int(fixed_through > 0 and k == fixed_through)
        for second in range(first_second, hi):
            pos = second - seconds[0]
            weight = (second - lo) / (hi - lo)
            active = states[second].p_mw
            for axis, columns in variables.items():
                program.constraint(
                    {columns[k]: 1 - weight, columns[k + 1]: weight},
                    *headrooms[axis][pos],
                    name="availability",
                )
            for branch, buses, members in roots:
                spare = fsum(load_lower_mw[pos][b] for b in buses) - fsum(
                    active[i] for i in members
                )
                if loss_bounds is not None:
                    spare += loss_bounds[pos - loss_start][branch]
                terms: dict[int, float] = {}
                for i in members:
                    if i in variables:
                        terms[variables[i][k]] = 1 - weight
                        terms[variables[i][k + 1]] = weight
                program.constraint(
                    terms, ub=max(0, spare - receiving_margin_mw), name="receiving"
                )
    started = perf_counter()
    result = program.solve(time_limit_seconds=_LINEAR_SOLVE_LIMIT_SECONDS)
    retained_residual = (
        _retained_violation(program, variables, prior)
        if incumbent and not result.success
        else None
    )
    if (
        result.status == 2
        and retained_residual is not None
        and retained_residual[1] <= _REPRESENTATION_RESERVE_MW
    ):
        # The exact device check admits the retained path. Its affine LP
        # representation can still differ within the numerical reserve.
        remaining = _LINEAR_SOLVE_LIMIT_SECONDS - (perf_counter() - started)
        if remaining > 0:
            result = program.solve(time_limit_seconds=remaining, presolve=False)
    if not result.success or result.x is None:
        residual = ""
        if retained_residual is not None:
            row, error = retained_residual
            residual = f" Retained correction maximum violation: {row} {error:.6g} MW."
        raise ValueError(
            f"segmented renewable selection failed: {result.message}{residual}"
        )
    values = result.x
    selected = tuple(
        i
        for i, columns in variables.items()
        if reserve_device_roster
        or i in prior
        or max(abs(values[j]) for j in columns) > 1e-8
    )
    if not selected:
        return None
    # The affine LP and the exact held response can differ near an active limit.
    # Reconstruct a smaller correction from the same incumbent before giving up
    # the release. Every trial keeps the released prefix and return target pinned.
    retained_energy = 0.0 if incumbent is None else incumbent.left_sample_energy_mwh

    def delta_at_knot(axis: int, k: int, fraction: float) -> float:
        retained = prior.get(axis, zero)[k]
        if k <= fixed_through or k == len(seconds) - 1:
            return retained
        revision = fraction * (float(values[variables[axis][k]]) - retained)
        # An LP perturbation smaller than the spacing of the installed output
        # can cross a rounding boundary when added to the reference. Keep the
        # already certified knot in that case and recheck the complete command.
        if axis in prior and abs(revision) < ulp(states[seconds[k]].p_mw[axis] + retained):
            return retained
        return retained + revision

    reconstruction_error: ValueError | None = None
    for fraction in _CORRECTION_FRACTIONS:
        additions = tuple(
            tuple(delta_at_knot(axis, k, fraction) for axis in selected)
            for k in range(len(seconds))
        )
        energy = fsum(
            fsum(row) * (seconds[k + 1] - seconds[k - 1]) / 7200
            for k, row in enumerate(additions[1:-1], 1)
        )
        if energy <= retained_energy:
            return incumbent
        targets = tuple(
            MultiDeviceState(
                p_mw=tuple(states[t].p_mw[i] + dy for i, dy in zip(selected, row, strict=True)),
                q_mvar=tuple(states[t].q_mvar[i] for i in selected),
                storage_energy_mwh={},
            )
            for t, row in zip(seconds, additions, strict=True)
        )
        try:
            commands = build_renewable_segment_commands(
                installed, selected, seconds, targets, certify_enclosure=certify_enclosure,
            )
        except ValueError as error:
            reconstruction_error = error
            continue
        if all(
            command_caps[i][k].command_low_mw <= power <= command_caps[i][k].command_high_mw
            for k, command in enumerate(commands)
            for i, power in zip(selected, command.p_mw, strict=True)
        ):
            return SegmentedRenewableCorrection(selected, seconds, additions, commands, energy)
        reconstruction_error = ValueError("a reconstructed renewable command is outside its segment limit")
    assert reconstruction_error is not None
    raise reconstruction_error
