"""Causal minute-load envelopes for single-microgrid tracking certificates."""

from fractions import Fraction as F
from functools import lru_cache
from math import inf, nextafter

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.control.contracts import PlantInputs
from oilfield_energy.modules.power_flow.contracts import PowerInterval

from .contracts_domain import BoundedBusLoad
from .contracts_unified import SingleForecastEnvelope, UnifiedDomain


def _change(start: float, end: float, fraction: float) -> PowerInterval:
    # Captured profiles use B(t) * (1 + noise(t)), |noise| <= fraction.
    # Outward bounds include binary64 rounding of the multiply and factor.
    a, b = F(start), F(end)
    factors = (F(nextafter(1 - fraction, -inf)), F(nextafter(1 + fraction, inf)))

    def extrema(base: F) -> tuple[F, F]:
        products = tuple(base * x for x in factors)
        return F(lower(min(products))), F(upper(max(products)))

    lo, hi = extrema(a)
    next_lo, next_hi = extrema(b)
    return PowerInterval(low=lower(next_lo - hi), high=upper(next_hi - lo))


def captured_load_changes(
    published: PlantInputs, buses: tuple[str, ...], steps: int, fraction: float
) -> tuple[tuple[BoundedBusLoad, ...], ...]:
    if not 0 <= fraction <= 1:
        raise ValueError("expected a bounded relative load disturbance")
    p = {x.bus_id: x.values for x in published.load_p}
    q = {x.bus_id: x.values for x in published.load_q}

    def delta(values: tuple[float, ...], k: int) -> PowerInterval:
        last = len(values) - 1
        # Captured inputs hold the published profile on the minute grid.
        i = min(k // published.step_minutes, last)
        j = min((k + 1) // published.step_minutes, last)
        return _change(values[i], values[j], fraction)

    return tuple(
        tuple(
            BoundedBusLoad(bus=b, p_mw=delta(p[b], k), q_mvar=delta(q[b], k))
            for b in buses
        )
        for k in range(steps)
    )


def nodes(
    domain: UnifiedDomain, k: int
) -> tuple[SingleForecastEnvelope, SingleForecastEnvelope]:
    last = len(domain.forecasts) - 1
    return domain.forecasts[min(k, last)], domain.forecasts[min(k + 1, last)]


def _tracking_nodes(domain: UnifiedDomain, k: int) -> tuple[SingleForecastEnvelope, SingleForecastEnvelope]:
    first, following = nodes(domain, k)
    return first, first if domain.research.track_outgoing_load_envelope else following


def bus_changes(domain: UnifiedDomain, k: int) -> tuple[BoundedBusLoad, ...]:
    if domain.load_changes:
        return domain.load_changes[min(k, len(domain.load_changes) - 1)]
    first, last = _tracking_nodes(domain, k)
    # Without a declared temporal correlation allow independent node errors.
    starts = {b.bus: b for b in first.loads}

    def difference(a: PowerInterval, b: PowerInterval) -> PowerInterval:
        return PowerInterval(
            low=lower(F(b.low) - F(a.high)), high=upper(F(b.high) - F(a.low))
        )

    return tuple(
        BoundedBusLoad(
            bus=b.bus,
            p_mw=difference(starts[b.bus].p_mw, b.p_mw),
            q_mvar=difference(starts[b.bus].q_mvar, b.q_mvar),
        )
        for b in last.loads
    )


def endpoint_forecast(
    domain: UnifiedDomain, k: int, start: SingleForecastEnvelope
) -> SingleForecastEnvelope:
    if domain.research.within_step_disturbance == "zero_order_hold":
        return start
    end = _tracking_nodes(domain, k)[1]
    changes = {b.bus: b for b in bus_changes(domain, k)}
    starts = {b.bus: b for b in start.loads}

    def bound(
        a: PowerInterval, delta: PowerInterval, b: PowerInterval
    ) -> PowerInterval:
        return PowerInterval(
            low=max(b.low, lower(F(a.low) + F(delta.low))),
            high=min(b.high, upper(F(a.high) + F(delta.high))),
        )

    return end.model_copy(
        update={
            "loads": tuple(
                BoundedBusLoad(
                    bus=b.bus,
                    p_mw=bound(starts[b.bus].p_mw, changes[b.bus].p_mw, b.p_mw),
                    q_mvar=bound(starts[b.bus].q_mvar, changes[b.bus].q_mvar, b.q_mvar),
                )
                for b in end.loads
            )
        }
    )


def path_forecast(domain: UnifiedDomain, k: int) -> SingleForecastEnvelope:
    first, last = nodes(domain, k)
    if domain.research.within_step_disturbance == "zero_order_hold" or first == last:
        return first
    path = _path_hull(first, last)
    if domain.research.separate_held_renewable_availability:
        # The successor state is checked against the new availability at the switch.
        return path.model_copy(update={"generation": first.generation})
    return path


def finite_path_forecast(domain: UnifiedDomain, k: int) -> SingleForecastEnvelope:
    """Use the declared interpolation rules for the finite device path."""
    path = path_forecast(domain, k)
    if not domain.research.check_finite_load_switch:
        return path
    first, _ = nodes(domain, k)
    return path.model_copy(update={"loads": first.loads})


@lru_cache(maxsize=512)
def _path_hull(
    first: SingleForecastEnvelope, last: SingleForecastEnvelope
) -> SingleForecastEnvelope:
    starts = {b.bus: b for b in first.loads}

    def hull(a: PowerInterval, b: PowerInterval) -> PowerInterval:
        return PowerInterval(low=min(a.low, b.low), high=max(a.high, b.high))

    next_generation = {g.resource_id: g.minimum_available_mw for g in last.generation}
    generation = tuple(
        g.model_copy(
            update={
                "minimum_available_mw": min(
                    g.minimum_available_mw, next_generation[g.resource_id]
                )
            }
        )
        for g in first.generation
    )
    return first.model_copy(
        update={
            "generation": generation,
            "loads": tuple(
                BoundedBusLoad(
                    bus=b.bus,
                    p_mw=hull(starts[b.bus].p_mw, b.p_mw),
                    q_mvar=hull(starts[b.bus].q_mvar, b.q_mvar),
                )
                for b in last.loads
            ),
        }
    )
