"""Propose an intra-minute renewable correction that returns to a retained state."""

from dataclasses import dataclass
from fractions import Fraction

from oilfield_energy.kernel.enclosures import lower
from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.modules.resources.api import (
    active_power_limits_at_q,
    build_renewable_segment_commands,
    renewable_segment_model,
)
from oilfield_energy.modules.resources.api import held_command_for_endpoint as held_command_for_endpoint
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
    TubeCommand,
)
from oilfield_energy.workflows.single_execution.contracts import (
    RENEWABLE_RESPONSE_TOLERANCE as RENEWABLE_RESPONSE_TOLERANCE,
)

from .replay_single_linear import downstream_buses


@dataclass(frozen=True)
class RenewableCorrection:
    axes: tuple[int, ...]
    peak_addition_mw: tuple[float, ...]
    rise_command: TubeCommand
    return_command: TubeCommand
    left_sample_energy_mwh: float


def select_renewable_correction(
    network: RadialEnvelope,
    installed: MultiDeviceModel,
    reference: MultiDevicePathTrace,
    available_lower_mw: tuple[tuple[float, ...], ...],
    load_lower_mw: tuple[tuple[float, ...], ...],
    *,
    observe_second: int,
    peak_second: int,
    receiving_margin_mw: float,
    use_firm_command_limit: bool,
) -> RenewableCorrection | None:
    """Screen a two-command correction using bounds available at observe_second.

    Both phases use the held-command response with a rescaled lag and ramp.
    Each plant command is bounded by its rating and optionally by its held
    segment's guaranteed availability. All proposed active paths are within
    the sampled availability floor and lossless receiving limit. The original
    minute boundary, storage and Q paths are retained. AC is verified separately.
    """
    samples = reference.samples
    if (
        len(samples) != 61
        or reference.step_seconds != 1
        or not 0 < observe_second < peak_second < 60
        or len(available_lower_mw) != 61 - observe_second
        or len(load_lower_mw) != len(available_lower_mw)
        or any(len(row) != len(installed.resources) for row in available_lower_mw)
        or any(len(row) != len(network.buses) for row in load_lower_mw)
        or receiving_margin_mw < 0
    ):
        raise ValueError("renewable correction requires matched one-second envelopes")
    opening, peak, terminal = (
        samples[second].state for second in (observe_second, peak_second, 60)
    )
    rise, fall = peak_second - observe_second, 60 - peak_second
    weight = tuple(
        min(Fraction(i, rise), Fraction(60 - observe_second - i, fall))
        for i in range(61 - observe_second)
    )
    axes = tuple(
        i for i, row in enumerate(installed.resources) if row.kind in ("wind", "pv")
    )
    if not axes:
        return None
    rise_model, fall_model = (
        renewable_segment_model(installed, axes, dt) for dt in (rise, fall)
    )
    settling = installed.settling_resolution
    ceiling: dict[int, Fraction] = {}
    command_caps: dict[int, tuple[float, float]] = {}
    for local, i in enumerate(axes):
        a, b = opening.p_mw[i], peak.p_mw[i]
        c = terminal.p_mw[i]
        dr, df = rise_model.resources[local], fall_model.resources[local]
        q_r = held_command_for_endpoint(
            opening.q_mvar[i], peak.q_mvar[i], rise_model.alpha_q, settling
        )
        q_f = held_command_for_endpoint(
            peak.q_mvar[i], terminal.q_mvar[i], fall_model.alpha_q, settling
        )
        p_r = held_command_for_endpoint(a, b, dr.alpha_p, settling)
        p_f = held_command_for_endpoint(b, c, df.alpha_p, settling)
        lower_r, upper_r = active_power_limits_at_q(dr, q_r)
        lower_f, upper_f = active_power_limits_at_q(df, q_f)
        if use_firm_command_limit:
            upper_r = min(upper_r, *(av[i] for av in available_lower_mw[: rise + 1]))
            upper_f = min(upper_f, *(av[i] for av in available_lower_mw[rise:]))
        if not (lower_r <= p_r <= upper_r and lower_f <= p_f <= upper_f):
            continue
        rise_end_at_cap = (1 - Fraction(dr.alpha_p)) * Fraction(a) + Fraction(
            dr.alpha_p
        ) * Fraction(upper_r)
        cap = min(
            dr.ramp_p_mw - (b - a),
            df.ramp_p_mw + (c - b),
            lower(min(Fraction(upper_r), rise_end_at_cap) - Fraction(b)),
        )
        if df.alpha_p < 1:
            alpha = Fraction(df.alpha_p)
            return_floor = (Fraction(c) - alpha * Fraction(lower_f)) / (1 - alpha)
            cap = min(cap, lower(return_floor - Fraction(b)))
        allowed = Fraction(cap)
        for j, w in enumerate(weight[1:-1], 1):
            point = samples[observe_second + j].state
            _, at_q = active_power_limits_at_q(installed.resources[i], point.q_mvar[i])
            limit = min(at_q, available_lower_mw[j][i])
            allowed = min(allowed, (Fraction(limit) - Fraction(point.p_mw[i])) / w)
        if allowed > 0:
            ceiling[i] = allowed
            command_caps[i] = upper_r, upper_f

    selected: dict[int, float] = {}
    positions = tuple(network.buses.index(row.bus) for row in installed.resources)
    subtrees = downstream_buses(network)
    for branch, edge in enumerate(network.branches):
        if edge.parent != network.slack:
            continue
        buses = subtrees[branch]
        members = tuple(i for i, bus in enumerate(positions) if bus in buses)
        supported = tuple(i for i in members if i in ceiling)
        total = sum((ceiling[i] for i in supported), Fraction(0))
        if not total:
            continue
        remaining = total
        for j, w in enumerate(weight[1:-1], 1):
            point = samples[j + observe_second].state
            net = sum((Fraction(load_lower_mw[j][b]) for b in buses), Fraction(0))
            net -= sum((Fraction(point.p_mw[i]) for i in members), Fraction(0))
            remaining = min(remaining, (net - Fraction(receiving_margin_mw)) / w)
        if remaining > 0:
            for i in supported:
                selected[i] = lower(Fraction("0.98") * remaining * ceiling[i] / total)
    if not selected:
        return None

    selected_axes = tuple(selected)

    def reduced(
        state: MultiDeviceState, additions: dict[int, float]
    ) -> MultiDeviceState:
        return MultiDeviceState(
            p_mw=tuple(state.p_mw[i] + additions.get(i, 0) for i in selected_axes),
            q_mvar=tuple(state.q_mvar[i] for i in selected_axes),
            storage_energy_mwh={},
        )

    first, middle, last = (
        reduced(opening, {}),
        reduced(peak, selected),
        reduced(terminal, {}),
    )
    ascent, descent = build_renewable_segment_commands(
        installed,
        selected_axes,
        (observe_second, peak_second, 60),
        (first, middle, last),
    )
    if any(
        up > command_caps[i][0] or down > command_caps[i][1]
        for i, up, down in zip(selected_axes, ascent.p_mw, descent.p_mw, strict=True)
    ):
        raise ValueError(
            "reconstructed subcycle command exceeds the proposed capabilities"
        )
    additions = tuple(selected[i] for i in selected_axes)
    energy = lower(sum(map(Fraction, additions), Fraction(0)) * sum(weight) / 3600)
    return RenewableCorrection(selected_axes, additions, ascent, descent, energy)
