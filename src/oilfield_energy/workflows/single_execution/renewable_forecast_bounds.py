"""Published load bounds and device net demand for renewable forecast checks."""

from dataclasses import dataclass
from fractions import Fraction

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
)
from oilfield_energy.modules.studies.api import (
    captured_load_observation_bounds,
    captured_renewable_observation_bounds,
)
from oilfield_energy.modules.studies.contracts import ExternalSample, SecondInputPolicy

from .contracts_renewable_forecast import (
    PowerRows,
    PublishedMinuteBounds,
    RenewableMeasurementBasis,
)

ExactPower = tuple[tuple[Fraction, ...], tuple[Fraction, ...]]


@dataclass(frozen=True)
class PublishedProfileAxes:
    active_mw: tuple[tuple[float, ...], ...]
    reactive_mvar: tuple[tuple[float, ...], ...]
    renewable_mw: dict[str, tuple[float, ...]]
    origin_second: int
    step_minutes: int

    def measurement_basis(
        self, minute: int, model: MultiDeviceModel, bus_ids: tuple[str, ...]
    ) -> RenewableMeasurementBasis:
        slot = minute // self.step_minutes
        return RenewableMeasurementBasis(
            disturbance_start_second=self.origin_second + 60 * minute,
            bus_ids=bus_ids,
            resource_ids=tuple(row.resource_id for row in model.resources),
            active_mw=tuple(axis[slot] for axis in self.active_mw),
            reactive_mvar=tuple(axis[slot] for axis in self.reactive_mvar),
            renewable_mw=tuple(
                self.renewable_mw[device.resource_id][slot]
                if device.kind in ("wind", "pv")
                else 0.0
                for device in model.resources
            ),
        )

    def observed_loads(
        self,
        minute: int,
        second: int,
        observed: ExternalSample,
        prior_second: int,
        prior: ExternalSample,
        policy: SecondInputPolicy,
        *,
        active_bounds: PowerRows | None = None,
    ) -> tuple[PowerRows, PowerRows]:
        """Return two-sided load bounds from only the two visible measurements."""
        slot = minute // self.step_minutes
        clock = self.origin_second + minute * 60

        def observed_axis(
            profile: tuple[tuple[float, ...], ...],
            current: tuple[float, ...],
            previous: tuple[float, ...],
        ) -> PowerRows:
            columns: list[tuple[PowerInterval, ...]] = []
            for axis, value, old in zip(profile, current, previous, strict=True):
                baseline = axis[slot]
                sign = -1 if baseline < 0 else 1
                bounds = captured_load_observation_bounds(
                    sign * value,
                    abs(baseline),
                    clock + second,
                    60 - second,
                    policy,
                    previous_observation=(clock + prior_second, sign * old),
                )
                columns.append(
                    tuple(PowerInterval(low=-bound.high, high=-bound.low) for bound in bounds)
                    if sign < 0
                    else bounds
                )
            return tuple(zip(*columns, strict=True))

        return (
            observed_axis(self.active_mw, observed.load_p_mw, prior.load_p_mw)
            if active_bounds is None
            else active_bounds,
            observed_axis(self.reactive_mvar, observed.load_q_mvar, prior.load_q_mvar),
        )

    def minute(
        self, minute: int, model: MultiDeviceModel, policy: SecondInputPolicy
    ) -> PublishedMinuteBounds:
        slot = minute // self.step_minutes
        clock = self.origin_second + minute * 60
        active = tuple(
            captured_load_observation_bounds(
                None, axis[min(slot, len(axis) - 1)], clock, 60, policy
            )
            for axis in self.active_mw
        )
        reactive: list[tuple[PowerInterval, ...]] = []
        for axis in self.reactive_mvar:
            baseline = axis[min(slot, len(axis) - 1)]
            bounds = captured_load_observation_bounds(None, abs(baseline), clock, 60, policy)
            reactive.append(
                tuple(PowerInterval(low=-bound.high, high=-bound.low) for bound in bounds)
                if baseline < 0
                else bounds
            )
        available: list[tuple[float, ...]] = []
        for device in model.resources:
            if device.kind not in ("wind", "pv"):
                available.append((0.0,) * 61)
                continue
            values = self.renewable_mw[device.resource_id]
            available.append(
                tuple(
                    bound.low
                    for bound in captured_renewable_observation_bounds(
                        None,
                        values[min(slot, len(values) - 1)],
                        device.p.high,
                        clock,
                        60,
                        policy,
                    )
                )
            )
        return PublishedMinuteBounds(
            tuple(zip(*active, strict=True)),
            tuple(zip(*reactive, strict=True)),
            tuple(zip(*available, strict=True)),
        )


def tighten_renewable_packet_forecast(
    current: PublishedMinuteBounds,
    basis: RenewableMeasurementBasis,
    model: MultiDeviceModel,
    policy: SecondInputPolicy,
    second: int,
    prior: ExternalSample,
    observed: ExternalSample,
) -> PublishedMinuteBounds:
    """Intersect signed load and availability with the two released measurements."""
    if (
        not 0 < second < 60
        or policy.step_seconds != 1
        or len(basis.active_mw) != len(basis.bus_ids)
        or len(basis.reactive_mvar) != len(basis.bus_ids)
        or len(basis.renewable_mw) != len(model.resources)
    ):
        raise ValueError("renewable feedback measurement basis differs from the admitted axes")
    profile = PublishedProfileAxes(
        tuple((v,) for v in basis.active_mw),
        tuple((v,) for v in basis.reactive_mvar),
        {},
        basis.disturbance_start_second,
        1,
    )
    p, q = profile.observed_loads(0, second, observed, second - 1, prior, policy)
    narrowed = current.tighten_loads(second, p, q)
    absolute_second = basis.disturbance_start_second + second
    available = tuple(
        tuple(
            band.low
            for band in captured_renewable_observation_bounds(
                measured,
                base,
                device.p.high,
                absolute_second,
                60 - second,
                policy,
                previous_observation=(absolute_second - 1, old),
            )
        )
        if device.kind in ("wind", "pv")
        else (0.0,) * (61 - second)
        for device, base, old, measured in zip(
            model.resources,
            basis.renewable_mw,
            prior.available_mw,
            observed.available_mw,
            strict=True,
        )
    )
    lower_mw = (
        *current.available_lower_mw[:second],
        *(
            tuple(max(old, new) for old, new in zip(earlier, latest, strict=True))
            for earlier, latest in zip(
                current.available_lower_mw[second:],
                zip(*available, strict=True),
                strict=True,
            )
        ),
    )
    return PublishedMinuteBounds(narrowed.active, narrowed.reactive, lower_mw)


def renewable_net_demand(
    bus_positions: tuple[int, ...],
    state: MultiDeviceState,
    active_load: tuple[PowerInterval, ...],
    reactive_load: tuple[PowerInterval, ...],
    corrected_axes: tuple[int, ...],
    additions_mw: tuple[float, ...],
) -> tuple[tuple[PowerInterval, ...], tuple[PowerInterval, ...]]:
    selected = dict(zip(corrected_axes, additions_mw, strict=True))
    device_power = (
        tuple(Fraction(p) + Fraction(selected.get(i, 0.0)) for i, p in enumerate(state.p_mw)),
        tuple(map(Fraction, state.q_mvar)),
    )
    injections = reference_bus_injections(bus_positions, len(active_load), device_power)
    return subtract_device_injections(active_load, reactive_load, injections)


def reference_bus_injections(
    bus_positions: tuple[int, ...],
    bus_count: int,
    device_power: ExactPower,
) -> ExactPower:
    active_injection = [Fraction(0)] * bus_count
    reactive_injection = [Fraction(0)] * bus_count
    for bus, p, q in zip(bus_positions, *device_power, strict=True):
        active_injection[bus] += p
        reactive_injection[bus] += q
    return tuple(active_injection), tuple(reactive_injection)


def subtract_device_injections(
    active_load: tuple[PowerInterval, ...],
    reactive_load: tuple[PowerInterval, ...],
    injections: ExactPower,
) -> tuple[tuple[PowerInterval, ...], tuple[PowerInterval, ...]]:
    active_injection, reactive_injection = injections
    return (
        tuple(
            PowerInterval(low=lower(Fraction(a.low) - p), high=upper(Fraction(a.high) - p))
            if p else a
            for a, p in zip(active_load, active_injection, strict=True)
        ),
        tuple(
            PowerInterval(low=lower(Fraction(a.low) - q), high=upper(Fraction(a.high) - q))
            if q else a
            for a, q in zip(reactive_load, reactive_injection, strict=True)
        ),
    )
