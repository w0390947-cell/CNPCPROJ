"""HiGHS candidate dispatch using a locally affine AC response."""

from fractions import Fraction
from math import acos, cos, inf, isfinite, pi, sin, tan

from oilfield_energy.modules.resources.api import active_settling_resolution, device_response
from oilfield_energy.modules.resources.contracts import TubeCommand

from ..contracts_linear_dispatch import CommandNetworkResponse, LinearDispatchInput
from .highs_model import HighsLinearModel

_MOVEMENT_FRACTION = 0.98
_POLYGON = tuple((cos(2 * pi * k / 12), sin(2 * pi * k / 12)) for k in range(12))
_RATING_FRACTION = cos(pi / 12)
# Vertices include the P/Q axes and every vertex of the 12-sided approximation.
_RENEWABLE_POLYGON = tuple(
    (cos(pi * (2 * k + 1) / 24), sin(pi * (2 * k + 1) / 24)) for k in range(24)
)
_RENEWABLE_RATING_FRACTION = cos(pi / 24)


def solve_linear_dispatch(inputs: LinearDispatchInput) -> TubeCommand:
    """Return a numerical candidate. The caller verifies the exact AC trajectory."""
    model, network = inputs.model, inputs.network
    n = len(model.resources)
    count = len(network.branch_ratings_mva)
    if (
        len(network.intercept) != 2 + network.bus_count + 4 * count
        or len(network.rows) != len(network.intercept)
        or any(len(row) != 2 * n for row in network.rows)
    ):
        raise ValueError("linear AC response axes differ")
    preferences = dict(inputs.preferred_renewable_endpoints_mw)
    weight = inputs.renewable_endpoint_weight
    if (
        not isfinite(weight)
        or not 0 <= weight <= 1
        or bool(preferences) != bool(weight)
        or len(preferences) != len(inputs.preferred_renewable_endpoints_mw)
        or any(
            not 0 <= i < n
            or model.resources[i].kind not in ("pv", "wind")
            or not isfinite(target)
            or target < 0
            for i, target in preferences.items()
        )
    ):
        raise ValueError(
            "renewable preferences require a weight and unique finite renewable targets"
        )
    lp = HighsLinearModel()
    renewable_polygon, renewable_rating_fraction = (
        (_RENEWABLE_POLYGON, _RENEWABLE_RATING_FRACTION)
        if inputs.refine_renewable_apparent_power
        else (_POLYGON, _RATING_FRACTION)
    )
    active: list[int] = []
    reactive: list[int] = []
    changes: list[int] = []
    for i, (resource, following) in enumerate(
        zip(model.resources, inputs.following.resources, strict=True)
    ):
        if resource.resource_id != following.resource_id:
            raise ValueError("linear dispatch resources differ at the next boundary")
        origin = inputs.state.p_mw[i]
        alpha = resource.alpha_p
        radius = _MOVEMENT_FRACTION * resource.ramp_p_mw / alpha
        ceiling = min(following.p.high, resource.p.high)
        if resource.endpoint_p_max_mw is not None:
            ceiling = min(ceiling, resource.endpoint_p_max_mw)
        renewable = resource.kind in ("wind", "pv")
        if renewable:
            ceiling -= min(1.2 * model.settling_resolution, (ceiling - resource.p.low) / 50)
        low = max(resource.p.low, origin - radius, origin + (following.p.low - origin) / alpha)
        high = min(resource.p.high, origin + radius, origin + (ceiling - origin) / alpha)
        if resource.kind == "storage":
            low = high = inputs.storage_command.p_mw[i]
        active_offset = (1 - alpha) * origin
        if renewable and high < low <= resource.p.high:
            # At a declining availability boundary the shared response can
            # settle at the minimum command even when its affine image cannot.
            endpoint = device_response(
                Fraction(origin),
                low,
                alpha,
                active_settling_resolution(model, resource),
            )
            if (
                following.p.low <= endpoint <= ceiling
                and abs(endpoint - origin) <= resource.ramp_p_mw
            ):
                high = low
                active_offset = float(endpoint) - alpha * low
        if renewable and low > high and origin > ceiling:
            # The ordinary 2% numerical margin can exhaust the command range
            # before a forecast drop. Only extend the downward candidate bound.
            low = max(
                resource.p.low,
                origin - 0.999 * resource.ramp_p_mw / alpha,
                origin + (following.p.low - origin) / alpha,
            )
        if low > high:
            raise ValueError(f"linear dispatch requires enough movement at {resource.resource_id}")
        active.append(lp.var(f"p_{i}", low, high, network.rows[0][i]))
        reactive.append(lp.var(f"q_{i}", resource.q.low, resource.q.high, network.rows[0][n + i]))
        changes.append(lp.var(f"q_change_{i}", lb=0, objective=0.002))
        pu, qu, change = active[-1], reactive[-1], changes[-1]
        q_before, alpha_q = inputs.state.q_mvar[i], model.alpha_q
        if i in preferences:
            deviation = lp.var(f"p_schedule_deviation_{i}", lb=0, objective=weight)
            goal = preferences[i] - active_offset
            for sign in (-1, 1):
                lp.constraint(
                    {pu: sign * alpha, deviation: -1},
                    ub=sign * goal,
                    name="renewable_endpoint_preference",
                )
        if renewable:
            rating = resource.s_mva * renewable_rating_fraction
            for x, y in renewable_polygon:
                lp.constraint({pu: x, qu: y}, ub=rating, name="device_apparent_power")
                before = x * active_offset + y * (1 - alpha_q) * q_before
                lp.constraint(
                    {pu: x * alpha, qu: y * alpha_q},
                    ub=rating - before,
                    name="device_apparent_power",
                )
        for sign in (-1, 1):
            lp.constraint(
                {qu: sign * alpha_q, change: -1},
                ub=sign * alpha_q * q_before,
                name="device_reactive_movement",
            )
            if resource.q_over_p is None:
                continue
            ratio = resource.q_over_p
            lp.constraint({pu: -ratio, qu: sign}, ub=0, name="device_reactive_capability")
            before = sign * (1 - alpha_q) * q_before - ratio * active_offset
            maximum_endpoint = active_offset + alpha * high
            margin = min(2e-8, max(0, maximum_endpoint * ratio) / 10)
            lp.constraint(
                {pu: -ratio * alpha, qu: sign * alpha_q},
                ub=-before - margin,
                name="device_reactive_capability",
            )

    lp.constraint(
        dict.fromkeys(changes, 1.0),
        ub=_MOVEMENT_FRACTION * model.aggregate_q_ramp_mvar,
        name="aggregate_reactive_movement",
    )
    coordinate = (*active, *reactive)

    def limit_row(
        index: int, lower: float, upper: float, name: str, response: CommandNetworkResponse = network,
    ) -> None:
        bias = response.intercept[index]
        lp.constraint(
            dict(zip(coordinate, response.rows[index], strict=True)),
            lower - bias,
            upper - bias,
            name=name,
        )

    def upper_combination(
        first: int, x: float, second: int, y: float, bound: float, name: str
    ) -> None:
        coefficients = (
            x * a + y * b for a, b in zip(network.rows[first], network.rows[second], strict=True)
        )
        bias = x * network.intercept[first] + y * network.intercept[second]
        lp.constraint(dict(zip(coordinate, coefficients, strict=True)), ub=bound - bias, name=name)

    limit_row(
        0,
        max(network.pcc_min_mw, inputs.candidate_import_floor_mw),
        network.pcc_max_mw,
        "pcc_import",
    )
    tangent = tan(acos(network.power_factor_minimum))
    pf_rows = len(lp.rows)
    for sign in (-1, 1):
        reserve = min(0.01, 0.1 * tangent * max(0, inputs.candidate_import_floor_mw))
        upper_combination(1, sign, 0, -tangent, -reserve, "pcc_power_factor")
    def limit_bus_voltage(response: CommandNetworkResponse, name: str) -> None:
        margin = inputs.candidate_voltage_margin_pu
        for i in range(response.bus_count):
            if i == response.slack_index:
                continue
            limit_row(
                2 + i,
                network.voltage_min_pu + margin,
                network.voltage_max_pu - margin,
                name,
                response,
            )

    limit_bus_voltage(network, "bus_voltage")
    following_voltage = inputs.following_voltage_response
    if following_voltage is not None:
        if (
            following_voltage.bus_count != network.bus_count
            or following_voltage.slack_index != network.slack_index
            or len(following_voltage.intercept) != len(network.intercept)
            or len(following_voltage.rows) != len(network.rows)
        ):
            raise ValueError("following linear AC response axes differ")
        limit_bus_voltage(following_voltage, "following_bus_voltage")
    start = 2 + network.bus_count
    for index, minimum_mw in inputs.candidate_receiving_floors:
        if not 0 <= index < count or not isfinite(minimum_mw) or minimum_mw < 0:
            raise ValueError(
                "receiving import floor requires a branch and a nonnegative finite MW value"
            )
        limit_row(start + 2 * count + index, minimum_mw, inf, "branch_receiving_import")
    receiving_with_floor = {index for index, _ in inputs.candidate_receiving_floors}
    for index, power_factor in inputs.candidate_receiving_power_factors:
        if not 0 <= index < count or not 0 < power_factor <= 1:
            raise ValueError("receiving power factor requires a branch and a ratio in (0, 1]")
        receiving_p = start + 2 * count + index
        if index not in receiving_with_floor:
            limit_row(receiving_p, 0, inf, "branch_receiving_import")
        receiving_tangent = tan(acos(power_factor))
        for sign in (-1, 1):
            upper_combination(
                receiving_p + count,
                sign,
                receiving_p,
                -receiving_tangent,
                0,
                "branch_receiving_power_factor",
            )
    for i, rating in enumerate(network.branch_ratings_mva):
        for terminal in (start + i, start + 2 * count + i):
            for x, y in _POLYGON:
                upper_combination(
                    terminal,
                    x,
                    terminal + count,
                    y,
                    rating * _RATING_FRACTION,
                    "branch_apparent_power",
                )
    result = lp.solve(time_limit_seconds=2)
    if result.status == 2 and not network.enforce_power_factor:
        # Preserve the best instantaneous margin when the site assesses PF over a day.
        lp.c[:] = [0.0] * len(lp.c)
        shortfall = lp.var("pcc_power_factor_shortfall_mvar", lb=0, objective=1)
        for row in lp.rows[pf_rows : pf_rows + 2]:
            row[shortfall] = -1.0
        result = lp.solve(time_limit_seconds=2)
    values = result.x
    if not result.success or values is None:
        raise ValueError("linear dispatch returned no optimal candidate: " + result.message)

    def clipped(index: int) -> float:
        return min(lp.ub[index], max(lp.lb[index], float(values[index])))

    p, q = tuple(map(clipped, active)), list(map(clipped, reactive))
    for i, resource in enumerate(model.resources):
        if resource.q_over_p is not None:
            limit = resource.q_over_p * p[i] * (1 - 1e-12)
            q[i] = min(limit, max(-limit, q[i]))
            # Either channel can settle at its target before the other. In
            # that case the LP's affine endpoint can miss the true Q/P cone.
            end_p = device_response(
                Fraction(inputs.state.p_mw[i]), p[i], resource.alpha_p,
                active_settling_resolution(model, resource),
            )
            q0 = inputs.state.q_mvar[i]
            end_q = device_response(Fraction(q0), q[i], model.alpha_q, model.settling_resolution)
            cap = Fraction(resource.q_over_p) * max(Fraction(0), end_p)
            if abs(end_q) > cap:
                # Bound both possible Q endpoints (lagged and settled). This
                # is a proposal only. Whole-box verification remains mandatory.
                sign = 1 if end_q > 0 else -1
                bound = max(0.0, float(cap) - 1e-10)
                inverse = (bound - sign * (1 - model.alpha_q) * q0) / model.alpha_q
                candidate = sign * min(sign * q[i], bound, inverse)
                q[i] = min(resource.q.high, limit, max(resource.q.low, -limit, candidate))
    return TubeCommand(p_mw=p, q_mvar=tuple(q))
