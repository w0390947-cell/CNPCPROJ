"""Network and time-varying device envelopes shared by all certificates."""

from fractions import Fraction as F
from math import ceil, floor
from typing import Literal

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.dispatch.contracts import RenewablePlanningTopology
from oilfield_energy.modules.power_flow.api import (
    certify_ac_box,
    certify_ac_box_with_branch_power,
    certify_affine_ac_path,
    downstream_buses,
    receiving_active_lower_bounds,
    refine_ac_balance_certificate,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACBoxCertificate,
    ACPathCertificate,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    DeviceState,
    DeviceTransition,
    TubeCommand,
    TubeResource,
)

from .contracts_unified import SingleForecastEnvelope, UnifiedDomain
from .load_dynamics import finite_path_forecast, path_forecast


def feeder_planning_topology(network: RadialEnvelope) -> RenewablePlanningTopology:
    subtrees = downstream_buses(network)
    return RenewablePlanningTopology(
        network.buses,
        network.slack,
        tuple(
            (i, subtrees[i])
            for i, branch in enumerate(network.branches)
            if branch.parent == network.slack
        ),
    )


def forecast_at(domain: UnifiedDomain, step: int) -> SingleForecastEnvelope:
    return domain.forecasts[min(step, len(domain.forecasts) - 1)]


def device_model_at(domain: UnifiedDomain, step: int) -> DeviceModel:
    floors = {
        r.resource_id: r.minimum_available_mw
        for r in path_forecast(domain, step).generation
    }
    opening = domain.opening_renewable_availability if step == 0 else {}

    def bounded(resource: TubeResource) -> TubeResource:
        key = resource.resource_id
        if (limit := opening.get(key)) is not None:
            return resource.model_copy(update={
                "p": PowerInterval(low=resource.p.low, high=limit.start_mw),
                "endpoint_p_max_mw": limit.end_mw,
            })
        if key in floors:
            return resource.model_copy(update={
                "p": PowerInterval(low=resource.p.low, high=min(resource.p.high, floors[key])),
            })
        return resource

    return domain.devices.model_copy(
        update={"resources": tuple(bounded(r) for r in domain.devices.resources)}
    )


def _bus_demands(
    domain: UnifiedDomain,
    box: DeviceBox,
    loads: SingleForecastEnvelope,
) -> tuple[tuple[PowerInterval, ...], tuple[PowerInterval, ...]]:
    demand = {v.bus: v for v in loads.loads}
    p: list[PowerInterval] = []
    q: list[PowerInterval] = []
    for bus in domain.network.buses:
        indices = [i for i, r in enumerate(domain.devices.resources) if r.bus == bus]
        p.append(
            PowerInterval(
                low=lower(
                    F(demand[bus].p_mw.low)
                    - sum((F(box.p_mw[i].high) for i in indices), F(0))
                ),
                high=upper(
                    F(demand[bus].p_mw.high)
                    - sum((F(box.p_mw[i].low) for i in indices), F(0))
                ),
            )
        )
        q.append(
            PowerInterval(
                low=lower(
                    F(demand[bus].q_mvar.low)
                    - sum((F(box.q_mvar[i].high) for i in indices), F(0))
                ),
                high=upper(
                    F(demand[bus].q_mvar.high)
                    - sum((F(box.q_mvar[i].low) for i in indices), F(0))
                ),
            )
        )
    return tuple(p), tuple(q)


def nominal_bus_demands(
    domain: UnifiedDomain, state: DeviceState, forecast: SingleForecastEnvelope,
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Map a fixed device state and load midpoints to net electrical bus demands."""
    loads = {load.bus: load for load in forecast.loads}
    p = [(loads[bus].p_mw.low + loads[bus].p_mw.high) / 2 for bus in domain.network.buses]
    q = [(loads[bus].q_mvar.low + loads[bus].q_mvar.high) / 2 for bus in domain.network.buses]
    indices = {bus: i for i, bus in enumerate(domain.network.buses)}
    for resource, active, reactive in zip(domain.devices.resources, state.p_mw, state.q_mvar, strict=True):
        i = indices[resource.bus]
        p[i] -= active
        q[i] -= reactive
    return tuple(p), tuple(q)


def _total_demand(values: tuple[PowerInterval, ...]) -> PowerInterval:
    return PowerInterval(
        low=lower(sum((F(x.low) for x in values), F(0))),
        high=upper(sum((F(x.high) for x in values), F(0))),
    )


def receiving_power_lower_on_transition(
    domain: UnifiedDomain,
    first: DeviceBox,
    last: DeviceBox,
    forecast: SingleForecastEnvelope,
    proof: ACBoxCertificate | ACPathCertificate,
) -> tuple[float, ...]:
    """Apply subtree balance to a previously certified affine device transition."""
    if not proof.certified:
        raise ValueError("receiving power bounds require a certified AC transition")
    initial_p, _ = _bus_demands(domain, first, forecast)
    final_p, _ = _bus_demands(domain, last, forecast)
    return receiving_active_lower_bounds(
        domain.network, initial_p, final_p, proof.branch_current_pu_bounds
    )


def finite_receiving_power_lower(
    domain: UnifiedDomain,
    step: int,
    first: DeviceBox,
    last: DeviceBox,
    proof: ACBoxCertificate | ACPathCertificate,
) -> tuple[float, ...]:
    """Include the right side of a held load switch in the line proof."""
    forecast = finite_path_forecast(domain, step)
    bounds = receiving_power_lower_on_transition(domain, first, last, forecast, proof)
    following = forecast_at(domain, step + 1)
    if forecast.loads == following.loads:
        return bounds
    right = require_finite_load_switch(domain, last, step)
    if right is None:
        return bounds
    right_bounds = receiving_power_lower_on_transition(
        domain, last, last, following, right
    )
    return tuple(map(min, bounds, right_bounds))


def require_finite_path_boundaries(
    domain: UnifiedDomain,
    step: int,
    first: DeviceBox,
    last: DeviceBox,
    proof: ACBoxCertificate | ACPathCertificate,
    receiving_branches: tuple[int, ...],
) -> None:
    """Check the following load opening and any required line directions."""
    if not receiving_branches:
        require_finite_load_switch(domain, last, step)
        return
    bounds = finite_receiving_power_lower(domain, step, first, last, proof)
    for branch in receiving_branches:
        if bounds[branch] < 0:
            raise ValueError(f"branch {branch} receiving power unproven ({bounds[branch]:.9g} MW)")


def _direction_failure(
    domain: UnifiedDomain,
    first: tuple[PowerInterval, ...],
    last: tuple[PowerInterval, ...],
    proof: ACBoxCertificate | ACPathCertificate,
) -> ACBoxCertificate | None:
    if domain.receiving_branches and proof.certified:
        bounds = receiving_active_lower_bounds(domain.network, first, last, proof.branch_current_pu_bounds)
        for branch in domain.receiving_branches:
            if bounds[branch] < 0:
                return ACBoxCertificate(
                    certified=False, reason=f"branch {branch} receiving power unproven ({bounds[branch]:.9g} MW)",
                )
    return None


def linear_transition_network_box(
    domain: UnifiedDomain, first: DeviceBox, last: DeviceBox, forecast: SingleForecastEnvelope,
) -> ACBoxCertificate:
    """Certify a linear device path with one interpolation time for all P/Q axes."""
    result = affine_transition_network_box(domain, first, last, forecast, maximum_bisections=0)
    assert isinstance(result, ACBoxCertificate)
    return result


def affine_transition_network_box(
    domain: UnifiedDomain,
    first: DeviceBox,
    last: DeviceBox,
    forecast: SingleForecastEnvelope,
    *,
    maximum_bisections: int,
) -> ACBoxCertificate | ACPathCertificate:
    initial_p, initial_q = _bus_demands(domain, first, forecast)
    final_p, final_q = _bus_demands(domain, last, forecast)
    proof = certify_affine_ac_path(
        domain.network, initial_p, initial_q, final_p, final_q,
        maximum_bisections=maximum_bisections,
    )
    return _direction_failure(domain, initial_p, final_p, proof) or proof


def standby_transition_network_box(
    domain: UnifiedDomain, transition: DeviceTransition, forecast: SingleForecastEnvelope,
) -> ACBoxCertificate:
    ordinary = unified_network_box(domain, transition.path, forecast)
    if ordinary.certified or not domain.research.project_standby_exchange:
        return ordinary
    return linear_transition_network_box(domain, transition.initial, transition.endpoint, forecast)


def finite_transition_network_box(
    domain: UnifiedDomain,
    transition: DeviceTransition,
    forecast: SingleForecastEnvelope,
    *,
    reusable: bool = False,
) -> ACBoxCertificate | ACPathCertificate:
    ordinary = unified_network_box(domain, transition.path, forecast, reusable=reusable)
    depth = domain.research.finite_backup_ac_bisections
    if ordinary.certified or not depth:
        return ordinary
    return affine_transition_network_box(
        domain, transition.initial, transition.endpoint, forecast, maximum_bisections=depth,
    )


def require_finite_load_switch(
    domain: UnifiedDomain, endpoint: DeviceBox, step: int
) -> ACBoxCertificate | None:
    """Check the right-hand opening point after a held load changes."""
    if not domain.research.check_finite_load_switch or step + 1 >= len(domain.forecasts):
        return None
    following = unified_network_box(domain, endpoint, forecast_at(domain, step + 1))
    if not following.certified:
        raise ValueError("AC at load switch: " + following.reason)
    return following


def linear_dispatch_network_box(domain: UnifiedDomain, first: TubeCommand, last: TubeCommand,
                                forecast: SingleForecastEnvelope, begin: F, end: F) -> ACBoxCertificate:
    """All injections share one interpolation time. Preserve that correlation at the buses and PCC."""
    positions = {b: i for i, b in enumerate(domain.network.buses)}
    loads = {b.bus: b for b in forecast.loads}

    def axis(a: tuple[float, ...], b: tuple[float, ...], load_axis: Literal["p_mw", "q_mvar"]):
        left, right = [F(0)] * len(positions), [F(0)] * len(positions)
        for resource, v, w in zip(domain.devices.resources, a, b, strict=True):
            i = positions[resource.bus]
            left[i] += F(v)
            right[i] += F(w)
        def demand(lo: F, hi: F, start: F, stop: F) -> PowerInterval:
            slope = stop - start
            x, y = start + begin * slope, start + end * slope
            return PowerInterval(low=lower(lo - max(x, y)), high=upper(hi - min(x, y)))
        load = [loads[bus].p_mw if load_axis == "p_mw" else loads[bus].q_mvar for bus in domain.network.buses]
        boxes = tuple(demand(F(v.low), F(v.high), x, y) for v, x, y in zip(load, left, right, strict=True))
        total = demand(sum((F(v.low) for v in load), F(0)), sum((F(v.high) for v in load), F(0)),
                       sum(left, F(0)), sum(right, F(0)))
        return boxes, total

    p, total_p = axis(first.p_mw, last.p_mw, "p_mw")
    q, total_q = axis(first.q_mvar, last.q_mvar, "q_mvar")
    proof = refine_ac_balance_certificate(domain.network, certify_ac_box(domain.network, p, q), total_p, total_q)
    return _direction_failure(domain, p, p, proof) or proof


def initial_network_box(
    domain: UnifiedDomain,
    box: DeviceBox,
    loads: SingleForecastEnvelope,
) -> tuple[ACBoxCertificate, tuple[PowerInterval, ...]]:
    """Enclose the startup state and its signed sending-end branch power."""
    p, q = _bus_demands(domain, box, loads)
    certificate, sending_power = certify_ac_box_with_branch_power(domain.network, p, q)
    certificate = refine_ac_balance_certificate(
        domain.network, certificate, _total_demand(p), _total_demand(q)
    )
    return _direction_failure(domain, p, p, certificate) or certificate, sending_power


def unified_network_box(
    domain: UnifiedDomain,
    box: DeviceBox,
    loads: SingleForecastEnvelope,
    *,
    reusable: bool = False,
) -> ACBoxCertificate:
    p, q = _bus_demands(domain, box, loads)
    net_p, net_q = _total_demand(p), _total_demand(q)
    if reusable:
        # Nearby proposals can share an outward rational AC box. Failure retries
        # the original tight enclosure; no physical limit or guarantee is relaxed.
        def grid(x: PowerInterval) -> PowerInterval:
            return PowerInterval(
                low=lower(F(floor(F(x.low) * 40), 40)),
                high=upper(F(ceil(F(x.high) * 40), 40)),
            )

        coarse = certify_ac_box(
            domain.network, tuple(grid(x) for x in p), tuple(grid(x) for x in q)
        )
        coarse = refine_ac_balance_certificate(domain.network, coarse, net_p, net_q)
        if coarse.certified and _direction_failure(domain, p, p, coarse) is None:
            return coarse
    proof = refine_ac_balance_certificate(
        domain.network, certify_ac_box(domain.network, p, q), net_p, net_q
    )
    return _direction_failure(domain, p, p, proof) or proof
