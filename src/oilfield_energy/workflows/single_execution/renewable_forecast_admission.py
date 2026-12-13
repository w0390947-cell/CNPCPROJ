"""Certify a proposed held-command suffix before allowing its simulated release."""

from collections.abc import Callable
from fractions import Fraction
from math import isfinite, lcm

from oilfield_energy.kernel.enclosures import lower, sum_binary, upper
from oilfield_energy.modules.power_flow.api import (
    certify_sampled_ac_window,
    downstream_buses,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval, RadialEnvelope
from oilfield_energy.modules.resources.api import RenewableHoldReplay, replay_renewable_held_minute
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDevicePathTrace,
    MultiDeviceState,
    RenewableHeldMinuteTrace,
    RenewableHoldSchedule,
    TubeCommand,
)

from .contracts_renewable_forecast import (
    RENEWABLE_RESPONSE_TOLERANCE,
    ForecastAdmissionProof,
    PublishedMinuteBounds,
    ValueRows,
)
from .renewable_forecast_bounds import reference_bus_injections, subtract_device_injections

Demand = tuple[tuple[PowerInterval, ...], tuple[PowerInterval, ...]]
InjectionDelta = tuple[Fraction, Fraction, Fraction, Fraction]
OpeningCommands = tuple[tuple[str, ...], tuple[int, ...], tuple[TubeCommand, ...]]


class RenewableForecastAdmission:
    """Bind published disturbances and the retained trajectory to one two-minute packet."""

    def __init__(
        self,
        network: RadialEnvelope,
        model: MultiDeviceModel,
        references: tuple[MultiDevicePathTrace, MultiDevicePathTrace],
        forecasts: tuple[PublishedMinuteBounds, ...],
        *,
        clock: Callable[[], float],
    ) -> None:
        first, second = references
        if (
            len(forecasts) != 3
            or any(
                path.duration_seconds != 60
                or path.step_seconds != 1
                or tuple(sample.elapsed_seconds for sample in path.samples) != tuple(range(61))
                or path.interventions
                for path in references
            )
            or first.samples[-1].state != second.samples[0].state
        ):
            raise ValueError(
                "forecast admission requires two continuous reference minutes and their incoming boundary"
            )
        states = tuple(sample.state for sample in (*first.samples[:-1], *second.samples))
        if any(
            len(state.p_mw) != len(model.resources) or len(state.q_mvar) != len(model.resources)
            for state in states
        ):
            raise ValueError("forecast admission reference states differ from the resource axes")
        self._validate_forecasts(forecasts, len(network.buses), len(model.resources))
        self.network = network
        self.model = model
        self.states = states
        self.references = references
        self.forecasts = forecasts
        self.clock = clock
        self.power = tuple(
            (tuple(map(Fraction, state.p_mw)), tuple(map(Fraction, state.q_mvar)))
            for state in states
        )
        self.buses = tuple(network.buses.index(row.bus) for row in model.resources)
        self.reference_injections = tuple(
            reference_bus_injections(self.buses, len(network.buses), power) for power in self.power
        )
        self.resource_axes = {row.resource_id: i for i, row in enumerate(model.resources)}
        self.renewables = tuple(
            i for i, row in enumerate(model.resources) if row.kind in ("wind", "pv")
        )
        self._opening_trace: tuple[OpeningCommands, RenewableHeldMinuteTrace] | None = None
        self._held_replay = RenewableHoldReplay(model)
        self.apparent_rating_squared = tuple(Fraction(row.s_mva) ** 2 for row in model.resources)
        self.reactive_to_active_limit = tuple(
            None if row.q_over_p is None else Fraction(row.q_over_p) for row in model.resources
        )
        subtrees = downstream_buses(network)
        self.feeders = {
            i: subtrees[i]
            for i, branch in enumerate(network.branches)
            if branch.parent == network.slack
        }
        if not self.feeders:
            raise ValueError("forecast admission has no receiving feeder")
        self.zeros = (PowerInterval(low=0.0, high=0.0),) * len(network.buses)
        rows: list[tuple[Demand, ...]] = []
        for minute, forecast in enumerate(forecasts[:2]):
            offset = minute * 60
            rows.append(
                tuple(
                    subtract_device_injections(p, q, injection)
                    for injection, p, q in zip(
                        self.reference_injections[offset : offset + 61],
                        forecast.active,
                        forecast.reactive,
                        strict=True,
                    )
                )
            )
        self.reference_demands = tuple(rows)
        self.final_incoming = subtract_device_injections(
            forecasts[-1].active[0],
            forecasts[-1].reactive[0],
            self.reference_injections[-1],
        )

    @staticmethod
    def _validate_forecasts(
        forecasts: tuple[PublishedMinuteBounds, ...], bus_count: int, resource_count: int
    ) -> None:
        if len(forecasts) != 3 or any(
            len(forecast.active) != 61
            or len(forecast.reactive) != 61
            or len(forecast.available_lower_mw) != 61
            or any(len(row) != bus_count for row in (*forecast.active, *forecast.reactive))
            or any(
                len(row) != resource_count or any(not isfinite(value) or value < 0 for value in row)
                for row in forecast.available_lower_mw
            )
            for forecast in forecasts
        ):
            raise ValueError(
                "forecast admission bounds must match the published axes and second clock"
            )

    def _check_deadline(self, deadline_at: float | None) -> None:
        if deadline_at is not None:
            now = self.clock()
            if not isfinite(deadline_at) or not isfinite(now):
                raise ValueError(
                    "forecast AC admission requires a finite monotonic deadline and clock"
                )
            if now > deadline_at:
                raise ValueError("forecast AC admission exceeded the command deadline")

    def _check_committed_prefix(
        self,
        schedule: RenewableHoldSchedule,
        retained: RenewableHoldSchedule | None,
        start_second: int,
        actual: tuple[MultiDeviceState, ...],
    ) -> None:
        candidate_axes = {key: i for i, key in enumerate(schedule.resource_ids)}
        unchanged_renewables = set(schedule.resource_ids)
        if retained is not None:
            fixed = tuple(second for second in retained.seconds if second <= start_second)
            proposed = tuple(second for second in schedule.seconds if second <= start_second)
            if (
                start_second == 0
                or not fixed
                or fixed[-1] != start_second
                or fixed != proposed
                or not set(retained.resource_ids).issubset(candidate_axes)
            ):
                raise ValueError(
                    "renewable revision changes the already committed command clock or axes"
                )
            for old, new in zip(
                retained.commands[: len(fixed) - 1],
                schedule.commands[: len(fixed) - 1],
                strict=True,
            ):
                for i, key in enumerate(retained.resource_ids):
                    j = candidate_axes[key]
                    if (old.p_mw[i], old.q_mvar[i]) != (new.p_mw[j], new.q_mvar[j]):
                        raise ValueError("renewable revision changes an already committed command")
            unchanged_renewables.difference_update(retained.resource_ids)
        new_axes = tuple(self.resource_axes[key] for key in unchanged_renewables)
        tolerance = Fraction(RENEWABLE_RESPONSE_TOLERANCE)
        if any(
            abs(Fraction(state.p_mw[i]) - Fraction(reference.p_mw[i])) > tolerance
            or abs(Fraction(state.q_mvar[i]) - Fraction(reference.q_mvar[i])) > tolerance
            for state, reference in zip(
                actual[: start_second + 1], self.states[: start_second + 1], strict=True
            )
            for i in new_axes
        ):
            raise ValueError("renewable revision changes the reference response before its release")

    def _command_power(
        self,
        schedule: RenewableHoldSchedule,
        retained: RenewableHoldSchedule | None,
        start_second: int,
        deadline_at: float | None,
    ) -> tuple[tuple[int, ...], tuple[tuple[Fraction, ...], ...]]:
        if (
            schedule.seconds[-1] != 120
            or start_second not in schedule.seconds[:-1]
            or not set(schedule.resource_ids).issubset(self.resource_axes)
        ):
            raise ValueError(
                "forecast admission requires renewable hold commands for the whole packet"
            )
        axes = tuple(self.resource_axes[key] for key in schedule.resource_ids)
        ratings = tuple(
            r.p.high if i in self.renewables else 0.0 for i, r in enumerate(self.model.resources)
        )
        first, second = self.references
        boundary = schedule.seconds.index(60)
        opening = (schedule.resource_ids, schedule.seconds[: boundary + 1], schedule.commands[:boundary])
        cached = self._opening_trace
        if cached is not None and opening == cached[0]:
            first_path = cached[1]
        else:
            first_path = replay_renewable_held_minute(
                self.model, first, (ratings,) * 61, schedule, 0, None, replay=self._held_replay
            )
            # The instance fixes the model, ratings, and first reference minute.
            self._opening_trace = (opening, first_path)
        self._check_deadline(deadline_at)
        second_path = replay_renewable_held_minute(
            self.model, second, (ratings,) * 61, schedule, 60,
            first_path.samples[-1].state, replay=self._held_replay,
        )
        self._check_deadline(deadline_at)
        actual = tuple(sample.state for sample in (*first_path.samples[:-1], *second_path.samples))
        self._check_committed_prefix(schedule, retained, start_second, actual)
        tolerance = Fraction(RENEWABLE_RESPONSE_TOLERANCE)
        for state, reference in zip(actual, self.states, strict=True):
            if state.q_mvar != reference.q_mvar and any(
                a != b and abs(Fraction(a) - Fraction(b)) > tolerance
                for a, b in zip(state.q_mvar, reference.q_mvar, strict=True)
            ):
                raise ValueError("forecast admission requires retained reactive trajectories")
        return axes, tuple(tuple(Fraction(state.p_mw[i]) for i in axes) for state in actual)

    def _injection_envelopes(
        self,
        axes: tuple[int, ...],
        proposed_active: tuple[tuple[Fraction, ...], ...],
        available_lower_mw: ValueRows,
        deadline_at: float | None,
    ) -> tuple[dict[int, InjectionDelta], ...]:
        """Bound the affine samples under the native renewable capability limits.

        Limited P cannot fall below the minimum of its nominal path, available
        output, and previous output. Aggregate Q slew is a convex interpolation,
        and renewable capability projection may move Q towards zero.
        """
        selected = set(axes)
        renewed = set(self.renewables)
        # Every input is a binary64 value or its exact fraction. A common
        # denominator keeps repeated interval and branch additions exact.
        # Availability includes the additional point after the second minute.
        floors = tuple(
            tuple(x.as_integer_ratio() for x in values)
            for values in (*available_lower_mw, self.forecasts[-1].available_lower_mw[0])
        )
        tolerance = Fraction(RENEWABLE_RESPONSE_TOLERANCE)
        scale = lcm(
            tolerance.denominator,
            *(value.denominator for pair in self.power for values in pair for value in values),
            *(value.denominator for values in proposed_active for value in values),
            *(den for values in floors for _, den in values),
        )

        def units(value: Fraction) -> int:
            return value.numerator * (scale // value.denominator)

        zero = 0
        uncertainty = units(tolerance)
        prior_p = [units(x) for x in self.power[0][0]]
        q_min = [units(x) for x in self.power[0][1]]
        q_max = q_min.copy()
        scale_squared = scale * scale
        curtailed: set[int] = set()
        possible_q_clip = False
        result: list[dict[int, InjectionDelta]] = []
        for second, ((active, reactive), row) in enumerate(
            zip(self.power, proposed_active, strict=True)
        ):
            if second % 30 == 0:
                self._check_deadline(deadline_at)
            change = dict(zip(axes, row, strict=True))
            base_p = tuple(map(units, active))
            base_q = tuple(map(units, reactive))
            p_range: list[tuple[int, int]] = []
            q_range: list[tuple[int, int]] = []
            for i, device in enumerate(self.model.resources):
                p = units(change[i]) if i in selected else base_p[i]
                q = base_q[i]
                if i in selected:
                    q_low, q_high = q - uncertainty, q + uncertainty
                    p_low, p_high = p - uncertainty, p + uncertainty
                else:
                    q_low = q_high = q
                    p_low = p_high = p
                if i in renewed:
                    p_low = max(zero, p_low)
                    num, den = floors[second][i]
                    current_floor = num * (scale // den)
                    if second == 120:
                        num, den = floors[-1][i]
                        current_floor = min(current_floor, num * (scale // den))
                    if second and p_high > current_floor:
                        curtailed.add(i)
                    if i in curtailed:
                        p_low = min(p_low, current_floor, prior_p[i])
                        q_peak = max(abs(q_low), abs(q_high))
                        ratio = self.reactive_to_active_limit[i]
                        rating = self.apparent_rating_squared[i]
                        if (
                            (p_high**2 + q_peak**2) * rating.denominator > rating.numerator * scale_squared
                            or ratio is not None
                            and q_peak * ratio.denominator > ratio.numerator * p_low
                        ):
                            if not device.q.low <= 0.0 <= device.q.high:
                                raise ValueError(
                                    f"unsupported reactive clipping domain for {device.resource_id}"
                                )
                            possible_q_clip = True
                prior_p[i] = p_low
                q_min[i] = min(q_min[i], q_low)
                q_max[i] = max(q_max[i], q_high)
                p_range.append((p_low, p_high))
                q_range.append((q_low, q_high))
            changes: dict[int, tuple[int, int, int, int]] = {}
            for i, (p0, q0, bus) in enumerate(zip(base_p, base_q, self.buses, strict=True)):
                p_lo, p_hi = p_range[i]
                q_lo, q_hi = q_range[i]
                if possible_q_clip:
                    q_lo, q_hi = q_min[i], q_max[i]
                    if i in renewed:
                        q_lo, q_hi = min(q_lo, zero), max(q_hi, zero)
                if p_lo == p0 == p_hi and q_lo == q0 == q_hi:
                    continue
                a, b, c, d = changes.get(bus, (zero,) * 4)
                changes[bus] = (
                    a + p_lo - p0,
                    b + p_hi - p0,
                    c + q_lo - q0,
                    d + q_hi - q0,
                )
            result.append({
                bus: (Fraction(a, scale), Fraction(b, scale), Fraction(c, scale), Fraction(d, scale))
                for bus, (a, b, c, d) in changes.items()
            })
        return tuple(result)

    def certify(
        self,
        proposal: RenewableHoldSchedule | None,
        start_second: int,
        available_lower_mw: ValueRows,
        deadline_at: float | None,
        observed_load_bounds: tuple[PublishedMinuteBounds, ...] | None = None,
        *,
        retained: RenewableHoldSchedule | None = None,
    ) -> ForecastAdmissionProof:
        """Reconstruct proposed commands, then prove the remaining forecast AC path.

        The availability rows start at the packet opening. The load bounds are
        published or intersected with measurements available at this decision.
        """
        self._check_deadline(deadline_at)
        if proposal is None and retained is not None:
            raise ValueError("a retained renewable schedule requires a proposed revision")
        if (
            not 0 <= start_second < 120
            or len(available_lower_mw) != 121
            or any(
                len(row) != len(self.model.resources)
                or any(not isfinite(value) or value < 0 for value in row)
                for row in available_lower_mw
            )
        ):
            raise ValueError("forecast admission must cover the remaining packet clock")
        forecasts = self.forecasts if observed_load_bounds is None else observed_load_bounds
        if observed_load_bounds is not None:
            self._validate_forecasts(forecasts, len(self.network.buses), len(self.model.resources))
        axes, proposed_active = (
            ((), ((),) * 121)
            if proposal is None
            else self._command_power(proposal, retained, start_second, deadline_at)
        )
        changes = self._injection_envelopes(axes, proposed_active, available_lower_mw, deadline_at)

        def demand_at(reference: Demand, second: int) -> Demand:
            if not changes[second]:
                return reference
            p, q = list(reference[0]), list(reference[1])
            for bus, (p_lo, p_hi, q_lo, q_hi) in changes[second].items():
                p[bus] = PowerInterval(
                    low=lower(Fraction(p[bus].low) - p_hi),
                    high=upper(Fraction(p[bus].high) - p_lo),
                )
                q[bus] = PowerInterval(
                    low=lower(Fraction(q[bus].low) - q_hi),
                    high=upper(Fraction(q[bus].high) - q_lo),
                )
            return tuple(p), tuple(q)

        minima: dict[int, float] = {}
        requests = 0

        def include(bounds: dict[int, float]) -> None:
            for i, value in bounds.items():
                minima[i] = min(minima.get(i, value), value)

        for minute in range(start_second // 60, 2):
            offset = minute * 60
            begin = max(0, start_second - offset)
            load = forecasts[minute]
            reference = self.reference_demands[minute][begin:]
            if load is not self.forecasts[minute]:
                reference = tuple(
                    subtract_device_injections(p, q, injection)
                    for injection, p, q in zip(
                        self.reference_injections[offset + begin : offset + 61],
                        load.active[begin:],
                        load.reactive[begin:],
                        strict=True,
                    )
                )
            rows = tuple(
                demand_at(point, offset + second) for second, point in enumerate(reference, begin)
            )
            root_lower = {
                branch: tuple(sum_binary(row[0][i].low for i in buses) for row in rows)
                for branch, buses in self.feeders.items()
            }

            def certify_window(first: int, last: int) -> None:
                nonlocal requests
                self._check_deadline(deadline_at)
                requests += 1
                p, q = zip(*rows[first : last + 1], strict=True)
                proof = certify_sampled_ac_window(self.network, p, q)
                if proof.certified:
                    # A common current enclosure permits one downstream loss floor.
                    losses = receiving_active_lower_bounds(
                        self.network,
                        self.zeros,
                        self.zeros,
                        proof.branch_current_pu_bounds,
                    )
                    lower_by_feeder = {
                        i: lower(min(values[first : last + 1]) + Fraction(losses[i]))
                        for i, values in root_lower.items()
                    }
                    if all(value > 0.0 for value in lower_by_feeder.values()):
                        include(lower_by_feeder)
                        return
                if last - first == 1:
                    why = proof.reason or "positive receiving direction unproven"
                    raise ValueError(f"forecast interval {offset + begin + first}: {why}")
                middle = (first + last) // 2
                certify_window(first, middle)
                certify_window(middle, last)

            for first in range(0, len(rows) - 1, 30):
                certify_window(first, min(first + 30, len(rows) - 1))
            self._check_deadline(deadline_at)
            incoming = self.reference_demands[1][0] if minute == 0 else self.final_incoming
            successor = forecasts[minute + 1]
            if successor is not self.forecasts[minute + 1]:
                incoming = subtract_device_injections(
                    successor.active[0],
                    successor.reactive[0],
                    self.reference_injections[offset + 60],
                )
            p, q = demand_at(incoming, offset + 60)
            proof = certify_sampled_ac_window(self.network, (p, p), (q, q))
            requests += 1
            if not proof.certified:
                raise ValueError(f"forecast incoming second {offset + 60}: {proof.reason}")
            receiving = receiving_active_lower_bounds(
                self.network, p, p, proof.branch_current_pu_bounds
            )
            bounds = {i: receiving[i] for i in self.feeders}
            if any(value <= 0.0 for value in bounds.values()):
                raise ValueError(
                    f"forecast incoming second {offset + 60}: receiving direction unproven"
                )
            include(bounds)
        self._check_deadline(deadline_at)
        return ForecastAdmissionProof(120 - start_second, requests, minima)
