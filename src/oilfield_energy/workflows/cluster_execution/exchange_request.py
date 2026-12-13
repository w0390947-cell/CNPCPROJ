"""Propose one incremental P/Q interval and a certified return to the retained trajectory."""

from collections.abc import Callable
from dataclasses import dataclass
from math import fsum, isfinite

from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import (
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
)
from oilfield_energy.modules.resources.api import (
    active_settling_resolution,
    certify_device_transition,
    execute_tube_command,
    held_command_for_endpoint,
    point_box,
    propagate_device_command,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceModel,
    DeviceState,
    TubeCommand,
)

from .contracts_safety import ClusterForecast, ClusterRegionDomain
from .finite_backup import rejoin_finite_backup
from .safety_controller import ClusterSafetyController
from .safety_network import model_at, nodal_demands
from .safety_verification import verify_task_deadlines

_Pair = tuple[float, float]
_Choice = tuple[int, ...]
_Menus = tuple[tuple[_Pair, ...], ...]
_Selector = Callable[
    [_Menus, _Pair, tuple[_Choice, ...], tuple[tuple[int, int], ...]], _Choice | None
]
_Row = tuple[float, float, TubeCommand, TubeCommand, DeviceState]


@dataclass(frozen=True)
class ExchangeProposal:
    """Point estimate and conditional commands. Always advance via the safety controller."""

    context_id: str
    minute: int
    nominal: _Pair
    requested: _Pair
    menus: _Menus
    selected: _Choice
    predicted: _Pair
    commands: tuple[TubeCommand, ...] | None
    recovery: tuple[TubeCommand, ...] | None
    recovery_opening: tuple[DeviceState, ...] | None
    rejected: tuple[tuple[_Choice, str], ...]
    regional_exclusions: tuple[tuple[int, int], ...]
    filtered: tuple[tuple[str, int], ...]

    def recovery_at(
        self, controller: ClusterSafetyController
    ) -> tuple[TubeCommand, ...] | None:
        if (
            controller.minute != self.minute + 1
            or controller.domain.context_id != self.context_id
            or controller.states != self.recovery_opening
            or self.recovery is None
            or not controller.steps
            or controller.steps[-1].commands != self.commands
        ):
            return None
        controller.certify_candidate(self.recovery)
        return self.recovery


def _exchange(
    region: ClusterRegionDomain, state: DeviceState, observed: ClusterForecast
) -> _Pair:
    p, q = nodal_demands(region, point_box(state), observed)
    flow = radial_point_observation(
        region.network,
        tuple(v.low for v in p),
        tuple(v.low for v in q),
        branch_powers=True,
    )
    return flow.pcc_p_mw, flow.pcc_q_mvar


def _distribute(
    model: DeviceModel,
    command: TubeCommand,
    channel: str,
    delta: float,
    kinds: tuple[str, ...] = ("pv", "wind"),
) -> TubeCommand:
    """Local response using only the region's own command margins."""
    values = list(command.p_mw if channel == "p_mw" else command.q_mvar)
    room: dict[int, tuple[float, float]] = {}
    for i, d in enumerate(model.resources):
        if channel == "p_mw" and d.kind in kinds:
            lo, hi, alpha = d.p.low, d.p.high, d.alpha_p
        elif channel == "q_mvar" and d.kind == "svg":
            lo, hi, alpha = d.q.low, d.q.high, model.alpha_q
        else:
            continue
        offered = (values[i] - lo if delta > 0 else hi - values[i]) * alpha
        if offered > 0:
            room[i] = (offered, alpha)
    total = fsum(x for x, _ in room.values())
    if not total:
        return command
    for i, (cap, alpha) in room.items():
        values[i] -= max(-1.0, min(1.0, delta / total)) * cap / alpha
    return command.model_copy(update={channel: tuple(values)})


def _offers(
    region: ClusterRegionDomain,
    state: DeviceState,
    observed: ClusterForecast,
    minute: int,
    base: TubeCommand,
    request: _Pair,
    retained: tuple[TubeCommand, ...],
    skipped: dict[str, int],
) -> tuple[_Pair, list[_Row]]:
    model = model_at(region, minute)
    nominal = propagate_device_command(model, state, base)
    following = retained[0]
    future = tuple(model_at(region, minute + t + 1) for t in range(len(retained) + 1))
    next_model = future[0]
    target = propagate_device_command(next_model, nominal, following)
    ref = _exchange(region, nominal, observed)
    rows: list[_Row] = [(0.0, 0.0, base, following, nominal)]
    for share in (0.125, 0.25, 0.5, 1.0):
        for p, q in (request, (request[0], 0.0), (0.0, request[1])):
            for kinds in (("wind", "pv"), ("pv",), ("wind",)) if p else ((),):
                candidate = _distribute(model, base, "p_mw", p * share, kinds)
                candidate = _distribute(model, candidate, "q_mvar", q * share)
                if any(row[2] == candidate for row in rows):
                    continue
                try:
                    # A lost recovery packet must leave the published backup
                    # usable. Check its first transitions before advertising an
                    # option. The joint controller still certifies the full tail.
                    box = certify_device_transition(
                        model, point_box(state), candidate
                    ).endpoint
                    validate_device_box(next_model, box)
                    for j, scheduled in enumerate(retained):
                        box = certify_device_transition(
                            future[j], box, scheduled
                        ).endpoint
                        validate_device_box(future[j + 1], box)
                    endpoint = propagate_device_command(model, state, candidate)
                    recovery = _restore(
                        region, minute + 1, endpoint, nominal, following
                    )
                    if (
                        propagate_device_command(next_model, endpoint, recovery)
                        != target
                    ):
                        raise ValueError("inverse not exact at minute two")
                    active, reactive = _exchange(region, endpoint, observed)
                except ValueError as exc:
                    key = f"{region.region}: {exc}"
                    skipped[key] = skipped.get(key, 0) + 1
                    continue
                rows.append(
                    (active - ref[0], reactive - ref[1], candidate, recovery, endpoint)
                )
                break
    return ref, rows


def _restore(
    region: ClusterRegionDomain,
    minute: int,
    state: DeviceState,
    nominal: DeviceState,
    command: TubeCommand,
) -> TubeCommand:
    model = model_at(region, minute)
    target = propagate_device_command(model, nominal, command)
    continued = propagate_device_command(model, state, command)
    p, q = list(command.p_mw), list(command.q_mvar)
    for i, d in enumerate(model.resources):
        if d.kind in ("pv", "wind") and continued.p_mw[i] != target.p_mw[i]:
            p[i] = held_command_for_endpoint(
                state.p_mw[i],
                target.p_mw[i],
                d.alpha_p,
                active_settling_resolution(model, d),
                command_bounds=(d.p.low, d.p.high),
            )
        if d.kind == "svg" and continued.q_mvar[i] != target.q_mvar[i]:
            q[i] = held_command_for_endpoint(
                state.q_mvar[i],
                target.q_mvar[i],
                model.alpha_q,
                model.settling_resolution,
                command_bounds=(d.q.low, d.q.high),
            )
    trial = command.model_copy(update=dict(p_mw=tuple(p), q_mvar=tuple(q)))
    execute_tube_command(model, state, trial)
    return trial


def propose_exchange(
    controller: ClusterSafetyController,
    observed: tuple[ClusterForecast, ...],
    request: _Pair,
    select: _Selector,
    *,
    maximum_shortfall: _Pair | None,
    maximum_attempts: int = 6,
) -> ExchangeProposal:
    """Positive increments mean more import. Pass None explicitly for best effort.

    Shortfall limits apply to the predicted increment on each axis, not an
    absolute grid setpoint. The next interval is reserved for recovery.
    """
    domain, minute, plan = controller.domain, controller.minute, controller.plan
    offset = minute - plan.start_minute
    if (
        controller.failure
        or controller.active_event is not None
        or domain.device_command_events
        or not controller.finite
        or not 0 <= offset < len(plan.commands) - 1
    ):
        raise ValueError("requires two available finite intervals without overrides")
    if (
        len(request) != 2
        or not all(map(isfinite, request))
        or maximum_attempts < 1
        or (
            maximum_shortfall is not None
            and (
                len(maximum_shortfall) != 2
                or not all(isfinite(v) and v >= 0 for v in maximum_shortfall)
            )
        )
    ):
        raise ValueError("invalid exchange request, tolerance or attempt limit")
    if controller.validate_observation(observed):
        raise ValueError("exchange requires an in-envelope opening observation")
    skipped: dict[str, int] = {}
    horizon = max(2, domain.policy.loss_recovery_minutes)
    tail = plan.commands[offset + 1 : offset + horizon]
    local = tuple(
        _offers(r, s, f, minute, c, request, tuple(row[i] for row in tail), skipped)
        for i, (r, s, f, c) in enumerate(
            zip(
                domain.regions,
                controller.states,
                observed,
                plan.commands[offset],
                strict=True,
            )
        )
    )
    nominal = fsum(p for (p, _), _ in local), fsum(q for (_, q), _ in local)
    menus = tuple(tuple((p, q) for p, q, *_ in rows) for _, rows in local)
    axes = {r.region: i for i, r in enumerate(domain.regions)}
    denied: dict[_Choice, str] = {}
    blocked: list[tuple[int, int]] = []
    result = (0,) * len(local)
    predicted = (0.0, 0.0)
    commands = recovery = opening = None
    for _ in range(maximum_attempts):
        choice = select(menus, request, tuple(denied), tuple(blocked))
        if choice is None:
            break
        if (
            len(choice) != len(local)
            or choice in denied
            or any(
                not 0 <= j < len(menus[i]) or (i, j) in blocked
                for i, j in enumerate(choice)
            )
        ):
            raise ValueError("selector returned invalid exchange options")
        rows = tuple(options[j] for (_, options), j in zip(local, choice, strict=True))
        delta = fsum(r[0] for r in rows), fsum(r[1] for r in rows)
        errors = tuple(abs(v - t) for v, t in zip(delta, request, strict=True))
        if fsum(errors) >= fsum(map(abs, request)):
            break
        if maximum_shortfall is not None and any(
            e > t for e, t in zip(errors, maximum_shortfall, strict=True)
        ):
            denied[choice] = "predicted residual exceeds requested tolerance"
            continue
        trial = tuple(r[2] for r in rows)
        restore = tuple(r[3] for r in rows)
        endpoint = tuple(r[4] for r in rows)
        try:
            admitted = controller.certify_candidate(trial)
            tail = rejoin_finite_backup(
                domain,
                admitted,
                minute + 1,
                tuple(point_box(s) for s in endpoint),
                restore,
            )
            verify_task_deadlines(domain, tail, tuple(controller.tasks.values()))
        except ValueError as exc:
            denied[choice] = str(exc)
            if (
                isinstance(exc, (NetworkEnvelopeFailure, PowerFactorEnvelopeFailure))
                and exc.region in axes
            ):
                i = axes[exc.region]
                if choice[i]:
                    blocked.append((i, choice[i]))
            continue
        result, predicted = choice, delta
        commands, recovery, opening = trial, restore, endpoint
        break
    return ExchangeProposal(
        domain.context_id,
        minute,
        nominal,
        request,
        menus,
        result,
        predicted,
        commands,
        recovery,
        opening,
        tuple(denied.items()),
        tuple(blocked),
        tuple(skipped.items()),
    )
