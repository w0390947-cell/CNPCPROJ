"""Prepare a feeder reactive-power candidate without moving active dispatch."""

from math import fsum

from oilfield_energy.modules.dispatch.highs import HighsLinearModel
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.resources.api import point_box, propagate_device_command
from oilfield_energy.modules.resources.contracts import DeviceState, TubeCommand
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at, cluster_nodal_demands
from oilfield_energy.workflows.cluster_execution.contracts import ClusterRegionDomain

from .replay_single_linear import downstream_buses

_ACTIVE_POWER_WEIGHT_FLOOR_MW = 0.004


def balance_feeder_reactive_power(
    region: ClusterRegionDomain,
    state: DeviceState,
    reference: TubeCommand,
    minute: int,
    *,
    preserve_total_svg_q: bool = False,
    weight_by_active_power: bool = False,
) -> TubeCommand:
    """Minimize estimated feeder reactive exchange by adjusting the local SVGs.

    A fixed regional SVG total preserves the lossless PCC exchange. AC losses
    and PCC power factor are checked independently when admitting the result.
    Active-power weighting prioritizes a lower |Q|/|P| on lightly loaded feeders.
    """
    model = cluster_model_at(region, minute)
    regulators = tuple(i for i, resource in enumerate(model.resources) if resource.kind == "svg")
    if not regulators:
        return reference
    endpoint = propagate_device_command(model, state, reference)
    budget = 0.98 * model.aggregate_q_ramp_mvar - fsum(
        abs(q - start)
        for i, (q, start) in enumerate(zip(endpoint.q_mvar, state.q_mvar, strict=True))
        if i not in regulators
    )
    if budget <= 0:
        return reference
    active, reactive = cluster_nodal_demands(region, point_box(endpoint), region.forecasts[minute])
    network = region.network
    flows = radial_point_observation(
        network,
        tuple((value.low + value.high) / 2 for value in active),
        tuple((value.low + value.high) / 2 for value in reactive),
        branch_powers=True,
    )
    subtrees = downstream_buses(network)
    buses = tuple(network.buses.index(resource.bus) for resource in model.resources)
    if any(bus == network.slack for i, bus in enumerate(buses) if i in regulators):
        raise ValueError("feeder reactive balancing requires downstream SVGs")
    solver = HighsLinearModel()
    changes: dict[int, int] = {}
    movements: list[int] = []
    alpha = model.alpha_q
    for i in regulators:
        resource = model.resources[i]
        original = state.q_mvar[i]
        if state.p_mw[i] != 0 or reference.p_mw[i] != 0:
            raise ValueError("reactive feeder balancing requires zero active power at each SVG")
        rating = 0.0 if resource.q_over_p is not None else resource.s_mva
        low = alpha * (max(-rating, resource.q.low) - original)
        high = alpha * (min(rating, resource.q.high) - original)
        value = solver.var(f"svg_change:{resource.resource_id}", low, high)
        movement = solver.var(f"svg_movement:{resource.resource_id}", 0, objective=0.005)
        for direction in (-1, 1):
            solver.constraint({value: direction, movement: -1}, ub=0)
        changes[i] = value
        movements.append(movement)
    solver.constraint(dict.fromkeys(movements, 1), ub=budget, name="total_svg_movement")
    if preserve_total_svg_q:
        total_change = fsum(endpoint.q_mvar[i] - state.q_mvar[i] for i in regulators)
        solver.constraint(
            dict.fromkeys(changes.values(), 1),
            lb=total_change,
            ub=total_change,
            name="retained_regional_svg_exchange",
        )
    for j, branch in enumerate(network.branches):
        if branch.parent != network.slack:
            continue
        subtree = subtrees[j]
        local = tuple(i for i in regulators if buses[i] in subtree)
        if not local:
            continue
        forecast_q = flows.receiving_q_mvar[j] + fsum(
            endpoint.q_mvar[i] - state.q_mvar[i] for i in local
        )
        weight = 1.0
        if weight_by_active_power:
            weight /= max(_ACTIVE_POWER_WEIGHT_FLOOR_MW, abs(flows.receiving_p_mw[j]))
        residual = solver.var(f"feeder_q:{j}", 0, objective=weight)
        for direction in (-1, 1):
            solver.constraint(
                {**{changes[i]: -direction for i in local}, residual: -1},
                ub=-direction * forecast_q,
                name="receiving_reactive_residual",
            )
    outcome = solver.solve(time_limit_seconds=2)
    if not outcome.success or outcome.x is None:
        raise ValueError(f"feeder reactive balance LP: {outcome.message}")
    targets = list(reference.q_mvar)
    for i, column in changes.items():
        resource = model.resources[i]
        targets[i] = min(
            resource.q.high, max(resource.q.low, state.q_mvar[i] + float(outcome.x[column]) / alpha)
        )
    return TubeCommand(p_mw=reference.p_mw, q_mvar=tuple(targets))
