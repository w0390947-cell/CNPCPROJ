"""Check a completed external cycle against the assumptions used at admission."""

from collections.abc import Iterator, Sequence
from fractions import Fraction
from typing import Literal

from oilfield_energy.modules.studies.contracts import ExternalCycle

from .contracts_unified import ForecastExcursion, SingleForecastEnvelope, UnifiedDomain
from .load_dynamics import endpoint_forecast, nodes, path_forecast

FAILURE_REASONS = {
    "boundary_load": "load observation left the declared forecast envelope",
    "boundary_availability": "renewable availability left the declared forecast envelope",
    "minute_load": "external load left the certified minute envelope",
    "endpoint_load_change": "external load left the certified minute envelope",
    "minute_availability": "external availability left the certified minute envelope",
    "opening_availability": "external availability fell below the certified opening trajectory",
}


def forecast_excursions(
    domain: UnifiedDomain, minute: int, observed: SingleForecastEnvelope, external: ExternalCycle,
) -> Iterator[ForecastExcursion]:
    """First offending sample per check, in historical replay priority order."""
    buses = {bus: i for i, bus in enumerate(external.bus_ids)}
    resources = {resource: i for i, resource in enumerate(external.resource_ids)}
    stride = external.policy.step_seconds
    last = len(external.samples) - 1

    if minute == 0 and domain.opening_renewable_availability:
        for index, sample in enumerate(external.samples):
            fraction = Fraction(index * stride, 60)
            for key, limit in domain.opening_renewable_availability.items():
                bound = (1 - fraction) * Fraction(limit.start_mw) + fraction * Fraction(limit.end_mw)
                if Fraction(sample.available_mw[resources[key]]) < bound:
                    yield ForecastExcursion(
                        second=index * stride, subject=key, constraint="opening_availability",
                    )
                    return

    def load_check(
        bounds: SingleForecastEnvelope, indices: Sequence[int],
        constraint: Literal["boundary_load", "minute_load", "endpoint_load_change"],
    ) -> Iterator[ForecastExcursion]:
        loads = [(buses[load.bus], load) for load in bounds.loads]
        for index in indices:
            sample = (
                external.closing_load
                if constraint != "boundary_load" and index == last and external.closing_load is not None
                else external.samples[index]
            )
            for i, load in loads:
                if not load.p_mw.contains(sample.load_p_mw[i]) or not load.q_mvar.contains(sample.load_q_mvar[i]):
                    yield ForecastExcursion(
                        second=external.start_second + index * stride, subject=load.bus, constraint=constraint,
                    )
                    return

    def availability_check(
        bounds: SingleForecastEnvelope, indices: Sequence[int],
        constraint: Literal["boundary_availability", "minute_availability"],
    ) -> Iterator[ForecastExcursion]:
        generation = [(resources[g.resource_id], g) for g in bounds.generation]
        for index in indices:
            for i, resource in generation:
                if external.samples[index].available_mw[i] < resource.minimum_available_mw:
                    yield ForecastExcursion(
                        second=external.start_second + index * stride, subject=resource.resource_id, constraint=constraint,
                    )
                    return

    current, boundary = nodes(domain, minute)
    yield from load_check(boundary, (last,), "boundary_load")
    yield from availability_check(boundary, (last,), "boundary_availability")
    corridor = path_forecast(domain, minute)
    held = domain.research.within_step_disturbance == "zero_order_hold"
    # The right-hand sample of a held signal belongs to the next minute.
    path = range(last if held else last + 1)
    load_path = range(last + 1) if external.closing_load is not None else path
    load_corridor = current if domain.research.track_outgoing_load_envelope else corridor
    yield from load_check(observed if held else load_corridor, load_path, "minute_load")
    if not held:
        yield from load_check(endpoint_forecast(domain, minute, observed), (last,), "endpoint_load_change")
    availability_path = range(last) if domain.research.separate_held_renewable_availability else path
    yield from availability_check(corridor, availability_path, "minute_availability")
