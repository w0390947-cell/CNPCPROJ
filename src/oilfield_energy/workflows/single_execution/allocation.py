"""Deterministic allocation candidates; no candidate is an execution permission."""

from oilfield_energy.modules.control.api import (
    balance_policy_command,
)
from oilfield_energy.modules.resources.api import (
    execute_tube_command,
    midpoint_state,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    TubeCommand,
    TubeResource,
)

from .contracts_unified import UnifiedDomain, UnifiedPlanCertificate
from .network import device_model_at, forecast_at


def renewable_regulators(
    domain: UnifiedDomain, initial: DeviceBox, start: int, end: int,
) -> tuple[int, ...]:
    """Rank renewable balancing channels when all idle PCS are already on target."""
    if (
        not domain.research.preserve_idle_inventory or not domain.energy_tasks
        or domain.economic_objective != "purchased_energy" or domain.protected_energy_schedule is not None
    ):
        return ()
    for i, device in enumerate(domain.devices.resources):
        if device.kind != "storage":
            continue
        task = next((row for row in domain.energy_tasks if row.resource_id in (device.resource_id, None)), None)
        if task is None or task.deadline_step < end or initial.p_mw[i].low != 0 or initial.p_mw[i].high != 0:
            return ()
        energy = task.interval(initial)
        if not task.energy_mwh.low <= energy.low <= energy.high <= task.energy_mwh.high:
            return ()
    # A regulating renewable starts from half its firm capacity in tracking_goals.
    # Bound its two-sided headroom by the achievable movement in one cycle.
    models = tuple(device_model_at(domain, k) for k in range(start, end + 1))
    headroom: dict[int, tuple[float, float]] = {}
    for i, device in enumerate(domain.devices.resources):
        if device.kind in ("wind", "pv"):
            cap = min(model.resources[i].p.high for model in models)
            room = min(device.ramp_p_mw, device.alpha_p * cap / 2)
            if room > 0:
                headroom[i] = (room, cap)
    return tuple(sorted(headroom, key=headroom.__getitem__, reverse=True))


def allocation_options(
    domain: UnifiedDomain, preferred: tuple[int | None, int | None], renewable: tuple[int, ...] = (),
) -> tuple[tuple[int | None, int | None, bool, bool], ...]:
    """Dynamic local, shared, constant-envelope, then alternate regulators."""
    p, q = preferred
    options = [(p, q, False, True), (p, q, True, True), (p, q, False, False)]
    options.extend((i, q, False, True) for i in renewable if i != p)
    resources = domain.devices.resources
    active = tuple(i for i, r in enumerate(resources) if r.p.high > r.p.low) or (None,)
    reactive = tuple(i for i, r in enumerate(resources) if r.q.high > r.q.low) or (
        None,
    )
    options.extend(
        (i, j, False, True) for i in active for j in reactive if (i, j) != preferred
    )
    return tuple(dict.fromkeys(options))[: domain.research.allocation_search_budget]


def _sum_projection(
    values: list[float], lows: list[float], highs: list[float], total: float
) -> list[float]:
    """Least-squares allocation to a box and a feasible aggregate setpoint."""
    total = min(sum(highs), max(sum(lows), total))
    left = min(lo - x for lo, x in zip(lows, values, strict=True))
    right = max(hi - x for hi, x in zip(highs, values, strict=True))
    for _ in range(60):
        shift = (left + right) / 2
        if (
            sum(
                min(hi, max(lo, x + shift))
                for x, lo, hi in zip(values, lows, highs, strict=True)
            )
            < total
        ):
            left = shift
        else:
            right = shift
    return [
        min(hi, max(lo, x + (left + right) / 2))
        for x, lo, hi in zip(values, lows, highs, strict=True)
    ]


def allocate_goal(
    model: DeviceModel,
    goal: TubeCommand,
    totals: tuple[float, float],
    preferred: tuple[int | None, int | None],
    shared: bool,
) -> TubeCommand:
    axes: list[tuple[float, ...]] = []
    for reactive, values, total, regulator in (
        (False, goal.p_mw, totals[0], preferred[0]),
        (True, goal.q_mvar, totals[1], preferred[1]),
    ):
        bounds = [r.q if reactive else r.p for r in model.resources]
        lows, highs = [x.low for x in bounds], [x.high for x in bounds]
        # Q/P coupling is applied before the final joint command projection.
        if reactive:
            for i, r in enumerate(model.resources):
                if r.q_over_p is not None:
                    cap = max(0.0, r.q_over_p * axes[0][i] - 1e-6)
                    lows[i], highs[i] = max(lows[i], -cap), min(highs[i], cap)
        current = [
            min(hi, max(lo, x)) for x, lo, hi in zip(values, lows, highs, strict=True)
        ]
        if not shared and regulator is not None:
            current[regulator] = min(
                highs[regulator],
                max(
                    lows[regulator],
                    total - sum(x for i, x in enumerate(current) if i != regulator),
                ),
            )
        if regulator is not None and (shared or abs(sum(current) - total) > 1e-10):
            current = _sum_projection(current, lows, highs, total)
        axes.append(tuple(current))
    return TubeCommand(p_mw=axes[0], q_mvar=axes[1])


def participation(
    model: DeviceModel,
    base: TubeCommand,
    preferred: tuple[int | None, int | None],
    shared: bool,
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    axes: list[tuple[float, ...]] = []
    for reactive, values, regulator in (
        (False, base.p_mw, preferred[0]),
        (True, base.q_mvar, preferred[1]),
    ):
        scores: list[float] = []
        for r, x in zip(model.resources, values, strict=True):
            bounds = r.q if reactive else r.p
            margin = max(0.0, min(bounds.high - x, x - bounds.low))
            if reactive and r.q_over_p is not None:
                margin = min(
                    margin, max(0.0, r.q_over_p * base.p_mw[len(scores)] - abs(x))
                )
            scores.append(margin if shared else 0.0)
        if regulator is not None and not any(scores):
            scores[regulator] = 1.0
        axes.append(tuple(scores))
    return axes[0], axes[1]


def future_model(domain: UnifiedDomain, step: int, end: int) -> DeviceModel:
    """Backward braking envelope for declining renewable availability.

    This is only a P construction bound; coupled P/Q and the complete safe tail
    still have to be certified. It does not label a rejected state unreachable.
    """
    model = device_model_at(domain, step)
    renewables = [i for i, r in enumerate(model.resources) if r.kind in ("wind", "pv")]
    if not renewables:
        return model
    last = model if end == step else device_model_at(domain, end)
    bounds = {i: last.resources[i].p.high for i in renewables}
    for k in range(end - 1, step - 1, -1):
        current = model if k == step else device_model_at(domain, k)
        for i in renewables:
            bounds[i] = _renewable_braking_cap(
                current.resources[i], bounds[i], model.settling_resolution, False,
            )
    return _cap_renewables(model, bounds)


def renewable_braking_models(
    domain: UnifiedDomain, *, fast_decrease: frozenset[int] = frozenset(),
) -> tuple[DeviceModel, ...]:
    """Construct the reserved limits at minute boundaries 1 through the deadline in one pass."""
    end = len(domain.forecasts)
    last = device_model_at(domain, end)
    bounds = {i: r.p.high for i, r in enumerate(last.resources) if r.kind in ("wind", "pv")}
    models = [last]
    for step in range(end - 1, 0, -1):
        model = device_model_at(domain, step)
        bounds = {
            i: _renewable_braking_cap(
                model.resources[i], bound, model.settling_resolution, True,
                near_limit=i in fast_decrease,
            )
            for i, bound in bounds.items()
        }
        models.append(_cap_renewables(model, bounds))
    return tuple(reversed(models))


def _renewable_braking_cap(
    resource: TubeResource, bound: float, resolution: float, reserve_command_margin: bool,
    *, near_limit: bool = False,
) -> float:
    movement = 0.98 * resource.ramp_p_mw
    if reserve_command_margin:
        # Leave headroom for the LP endpoint bound and for inward rounding of the state tube.
        bound = max(resource.p.low, bound - min(1.2 * resolution, (bound - resource.p.low) / 50))
        movement = (0.998 if near_limit else 0.96) * resource.ramp_p_mw
    decay = (
        max(bound, resolution) / (1 - resource.alpha_p) if resource.alpha_p < 1 else resource.p.high
    )
    return min(resource.p.high, bound + movement, decay)


def _cap_renewables(model: DeviceModel, bounds: dict[int, float]) -> DeviceModel:
    resources = list(model.resources)
    for i, high in bounds.items():
        resource = resources[i]
        resources[i] = resource.model_copy(update={"p": resource.p.model_copy(update={"high": high})})
    return model.model_copy(update={"resources": tuple(resources)})


def intervention_score(
    domain: UnifiedDomain, plan: UnifiedPlanCertificate, nominal: TubeCommand
) -> float:
    """Squared command intervention on each resource's declared MVA base."""
    assert plan.tracking is not None
    state = midpoint_state(plan.initial)
    score = 0.0
    for offset, policy in enumerate(plan.tracking.policies):
        k = plan.start_step + offset
        forecast = forecast_at(domain, k)
        model = device_model_at(domain, k)
        p = sum((b.p_mw.low + b.p_mw.high) / 2 for b in forecast.loads)
        q = sum((b.q_mvar.low + b.q_mvar.high) / 2 for b in forecast.loads)
        command = balance_policy_command(model, state, policy, p, q)
        score += sum(
            ((u - v) / r.s_mva) ** 2 + ((a - b) / r.s_mva) ** 2
            for r, u, v, a, b in zip(
                model.resources,
                command.p_mw,
                nominal.p_mw,
                command.q_mvar,
                nominal.q_mvar,
                strict=True,
            )
        )
        state = execute_tube_command(model, state, command)
    return score / len(plan.tracking.policies)
