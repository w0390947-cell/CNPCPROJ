"""Forecast bounds shared by single-member and joint fleet simulations."""

from collections.abc import Mapping
from dataclasses import replace
from hashlib import sha256
from math import nextafter

from oilfield_energy.modules.dispatch.contracts import IntervalDispatchInput
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import DeviceModel, MultiDeviceState
from oilfield_energy.modules.studies.api import captured_renewable_opening_end_mw
from oilfield_energy.modules.studies.contracts import ExternalSample, SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.contracts import ClusterForecast
from oilfield_energy.workflows.single_execution.api import device_model_at
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    FirmGeneration,
    OpeningRenewableAvailability,
    SingleForecastEnvelope,
    UnifiedDomain,
)

from .single_interval import IntervalNumericalPorts


def _load_box(first: float, last: float, fraction: float) -> PowerInterval:
    low, high = min(first, last), max(first, last)
    # Enclose interpolation, correlated weighting and the rounded disturbance factor.
    lower = low * (1 - fraction if low >= 0 else 1 + fraction)
    upper = high * (1 + fraction if high >= 0 else 1 - fraction)
    return PowerInterval(
        low=nextafter(lower, float("-inf"), steps=4) if lower else 0.0,
        high=nextafter(upper, float("inf"), steps=4) if upper else 0.0,
    )


def _interpolate(first: float, last: float, position: float) -> float:
    return first if first == last else (1 - position) * first + position * last


def forecast_minutes(
    ports: IntervalNumericalPorts, policy: SecondInputPolicy, *, hold_baseline: bool = False,
) -> tuple[ClusterForecast, ...]:
    inputs = ports.inputs
    available = {d.id: d.available_mw for d in inputs.renewables}
    rows: list[ClusterForecast] = []
    for period in range(len(inputs.purchase_price)):
        following = period if hold_baseline else min(period + 1, len(inputs.purchase_price) - 1)
        for minute in range(inputs.step_minutes):
            left, right = (
                minute / inputs.step_minutes,
                (minute + 1) / inputs.step_minutes,
            )

            def load_box(
                series: tuple[tuple[float, ...], ...],
            ) -> tuple[PowerInterval, ...]:
                if hold_baseline and policy.load_fraction == 0:
                    return tuple(PowerInterval(low=v, high=v) for v in series[period])
                return tuple(
                    _load_box(
                        _interpolate(a, b, left),
                        _interpolate(a, b, right),
                        policy.load_fraction,
                    )
                    for a, b in zip(series[period], series[following], strict=True)
                )

            def firm_power(resource_id: str) -> float:
                series = available.get(resource_id)
                if series is None:
                    return 0.0
                a, b = series[period], series[following]
                if hold_baseline and policy.renewable_fraction == 0:
                    return a
                minimum = min(_interpolate(a, b, left), _interpolate(a, b, right))
                return max(
                    0.0,
                    nextafter(
                        minimum * (1 - policy.renewable_fraction),
                        float("-inf"),
                        steps=4,
                    ),
                )

            rows.append(
                ClusterForecast(
                    load_p_mw=load_box(inputs.p_load_mw),
                    load_q_mvar=load_box(inputs.q_load_mvar),
                    available_mw=tuple(
                        firm_power(r.resource_id)
                        for r in ports.domain.devices.resources
                    ),
                )
            )
    return tuple(rows)


def firm_interval_inputs(
    port: IntervalNumericalPorts, forecasts: tuple[ClusterForecast, ...]
) -> IntervalDispatchInput:
    width = port.inputs.step_minutes
    indices = {r.resource_id: i for i, r in enumerate(port.domain.devices.resources)}
    return replace(
        port.inputs,
        renewables=tuple(
            replace(
                device,
                available_mw=tuple(
                    min(
                        row.available_mw[indices[device.id]]
                        for row in forecasts[begin : begin + width]
                    )
                    for begin in range(0, len(forecasts), width)
                ),
            )
            for device in port.inputs.renewables
        ),
    )


def fleet_start_state(
    initial: MultiDeviceState, devices: DeviceModel, available_mw: tuple[float, ...]
) -> MultiDeviceState:
    return initial.model_copy(
        update={
            "p_mw": tuple(
                min(p, available) if resource.kind in ("wind", "pv") else p
                for p, resource, available in zip(
                    initial.p_mw, devices.resources, available_mw, strict=True
                )
            )
        }
    )


def single_envelope(
    domain: UnifiedDomain, bounds: ClusterForecast
) -> SingleForecastEnvelope:
    return SingleForecastEnvelope(
        loads=tuple(
            BoundedBusLoad(bus=bus, p_mw=p, q_mvar=q)
            for bus, p, q in zip(
                domain.network.buses, bounds.load_p_mw, bounds.load_q_mvar, strict=True
            )
        ),
        generation=tuple(
            FirmGeneration(resource_id=r.resource_id, minimum_available_mw=p)
            for r, p in zip(domain.devices.resources, bounds.available_mw, strict=True)
            if r.kind in ("wind", "pv")
        ),
    )


def observed_single_envelope(
    domain: UnifiedDomain, sample: ExternalSample
) -> SingleForecastEnvelope:
    return single_envelope(
        domain,
        ClusterForecast(
            load_p_mw=tuple(PowerInterval(low=v, high=v) for v in sample.load_p_mw),
            load_q_mvar=tuple(PowerInterval(low=v, high=v) for v in sample.load_q_mvar),
            available_mw=sample.available_mw,
        ),
    )


def bind_opening_availability(
    ports: IntervalNumericalPorts, state: MultiDeviceState, observation: SingleForecastEnvelope,
    policy: SecondInputPolicy, availability: Mapping[str, tuple[float, ...]],
) -> IntervalNumericalPorts:
    """Bind a causal first-minute premise for a held profile with no execution events."""
    domain = ports.domain
    actual = {g.resource_id: g.minimum_available_mw for g in observation.generation}
    limits: dict[str, OpeningRenewableAvailability] = {}
    for firm, installed, p in zip(
        device_model_at(domain, 0).resources, domain.devices.resources, state.p_mw, strict=True,
    ):
        key = firm.resource_id
        if key not in actual or p <= firm.p.high or p > actual[key]:
            continue
        observed = actual[key]
        end = captured_renewable_opening_end_mw(observed, availability[key][0], installed.p.high, policy)
        if end >= firm.p.low:
            limits[key] = OpeningRenewableAvailability(start_mw=observed, end_mw=end)
    if not limits:
        return ports
    encoded = "|".join(f"{key}={value.model_dump_json()}" for key, value in limits.items())
    identity = sha256(f"{domain.context_id}|opening-renewable-v1|{encoded}".encode()).hexdigest()
    return replace(ports, domain=domain.model_copy(update={
        "context_id": identity,
        "devices": domain.devices.model_copy(update={"context_id": identity}),
        "opening_renewable_availability": limits,
    }))


def disturbance_ports(
    ports: IntervalNumericalPorts,
    initial: MultiDeviceState,
    policy: SecondInputPolicy,
) -> tuple[IntervalNumericalPorts, MultiDeviceState]:
    domain = ports.domain
    held = domain.research.forecast_interpolation == "hold"
    bounds = forecast_minutes(ports, policy, hold_baseline=held)
    terminal = fleet_start_state(
        initial,
        domain.devices,
        tuple(
            min(row.available_mw[i] for row in bounds)
            for i in range(len(domain.devices.resources))
        ),
    )
    track_outgoing = held and policy.load_fraction > 0
    version = "fleet-forecast-v3" if track_outgoing else "fleet-forecast-v2"
    forecast_key = f"{version}:{domain.context_id}:{domain.research.forecast_interpolation}:{policy.model_dump_json()}"
    identity = sha256(forecast_key.encode("utf-8")).hexdigest()
    domain = domain.model_copy(
        update={
            "context_id": identity,
            "devices": domain.devices.model_copy(update={"context_id": identity}),
            "terminal_command": domain.terminal_command.model_copy(
                update={"p_mw": terminal.p_mw}
            ),
            "forecasts": tuple(single_envelope(domain, row) for row in bounds),
            "research": domain.research.model_copy(
                update={
                    "load_relative_error": policy.load_fraction,
                    "track_outgoing_load_envelope": track_outgoing,
                    "wind_nameplate_error": policy.renewable_fraction,
                    "pv_nameplate_error": policy.renewable_fraction,
                    "within_step_disturbance": "zero_order_hold" if held and policy.load_fraction == 0
                    else "bounded_load_change",
                    "source": "Declared native-second perturbation bounds around the saved fleet forecasts",
                }
            ),
        }
    )
    updated = replace(ports, domain=domain, inputs=firm_interval_inputs(ports, bounds))
    first = device_model_at(domain, 0)
    return updated, fleet_start_state(initial, first, tuple(r.p.high for r in first.resources))
