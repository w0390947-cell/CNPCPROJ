"""Network and time-varying device envelopes shared by all certificates."""

from fractions import Fraction as F
from math import ceil, floor

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import (
    certify_ac_box,
    certify_ac_box_with_branch_power,
    refine_ac_balance_certificate,
)
from oilfield_energy.modules.power_flow.contracts import ACBoxCertificate, PowerInterval
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    TubeCommand,
)

from .contracts_unified import SingleForecastEnvelope, UnifiedDomain
from .load_dynamics import path_forecast


def forecast_at(domain: UnifiedDomain, step: int) -> SingleForecastEnvelope:
    return domain.forecasts[min(step, len(domain.forecasts) - 1)]


def device_model_at(domain: UnifiedDomain, step: int) -> DeviceModel:
    floors = {
        r.resource_id: r.minimum_available_mw
        for r in path_forecast(domain, step).generation
    }
    return domain.devices.model_copy(
        update={
            "resources": tuple(
                r.model_copy(
                    update={
                        "p": PowerInterval(
                            low=r.p.low, high=min(r.p.high, floors[r.resource_id])
                        )
                    }
                )
                if r.resource_id in floors
                else r
                for r in domain.devices.resources
            )
        }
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


def _total_demand(values: tuple[PowerInterval, ...]) -> PowerInterval:
    return PowerInterval(
        low=lower(sum((F(x.low) for x in values), F(0))),
        high=upper(sum((F(x.high) for x in values), F(0))),
    )


def linear_dispatch_network_box(domain: UnifiedDomain, first: TubeCommand, last: TubeCommand,
                                forecast: SingleForecastEnvelope, begin: F, end: F) -> ACBoxCertificate:
    """All injections share one interpolation time. Preserve that correlation at the buses and PCC."""
    positions = {b: i for i, b in enumerate(domain.network.buses)}
    loads = {b.bus: b for b in forecast.loads}

    def axis(a, b, load_axis):
        left, right = [F(0)] * len(positions), [F(0)] * len(positions)
        for resource, v, w in zip(domain.devices.resources, a, b, strict=True):
            i = positions[resource.bus]
            left[i] += F(v)
            right[i] += F(w)
        def demand(lo, hi, start, stop):
            slope = stop - start
            x, y = start + begin * slope, start + end * slope
            return PowerInterval(low=lower(lo - max(x, y)), high=upper(hi - min(x, y)))
        load = [getattr(loads[bus], load_axis) for bus in domain.network.buses]
        boxes = tuple(demand(F(v.low), F(v.high), x, y) for v, x, y in zip(load, left, right, strict=True))
        total = demand(sum((F(v.low) for v in load), F(0)), sum((F(v.high) for v in load), F(0)),
                       sum(left, F(0)), sum(right, F(0)))
        return boxes, total

    p, total_p = axis(first.p_mw, last.p_mw, "p_mw")
    q, total_q = axis(first.q_mvar, last.q_mvar, "q_mvar")
    return refine_ac_balance_certificate(domain.network, certify_ac_box(domain.network, p, q), total_p, total_q)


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
    return certificate, sending_power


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
        if coarse.certified:
            return coarse
    return refine_ac_balance_certificate(
        domain.network, certify_ac_box(domain.network, p, q), net_p, net_q
    )
