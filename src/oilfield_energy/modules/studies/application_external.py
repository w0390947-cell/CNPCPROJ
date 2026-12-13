"""Counter-based bounded correlated signals, independent of integration step."""

from collections.abc import Mapping
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
from json import dumps
from math import acos, isfinite, prod, tan, ulp

from oilfield_energy.kernel.enclosures import affine_power_bounds, lower, upper
from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.control.contracts import PlantInputs
from oilfield_energy.modules.resources.contracts import DeviceModel

from .contracts import StudySpec
from .contracts_external import (
    DisturbanceSettings,
    ExecutionEvent,
    ExternalCycle,
    ExternalLoad,
    ExternalSample,
    RandomExecutionEvent,
    RenewableExecutionEvent,
    SecondInputPolicy,
)
from .domain import load_shape, pv_shape, wind_shape


@lru_cache(maxsize=4096)
def _noise_knot(seed: int, key: str, index: int) -> float:
    """Reuse a counter knot across samples. No plant, time series or state is cached."""
    digest = sha256(f"{seed}:{key}:{index}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / (2**64 - 1) * 2 - 1


def _noise(policy: DisturbanceSettings | RandomExecutionEvent, key: str, second: int) -> float:
    k, remainder = divmod(second, policy.correlation_seconds)
    f = remainder / policy.correlation_seconds
    return (1 - f) * _noise_knot(policy.seed, key, k) + f * _noise_knot(policy.seed, key, k + 1)


def _captured_power_roundoff_mw(baseline_mw: float, capacity_mw: float | None = None) -> Fraction:
    scale = baseline_mw if capacity_mw is None else max(baseline_mw, capacity_mw)
    return 128 * Fraction(ulp(scale))


def captured_renewable_opening_end_mw(
    opening_mw: float,
    baseline_mw: float,
    capacity_mw: float,
    policy: SecondInputPolicy,
) -> float:
    """End of a lower chord for a held captured profile without execution events.

    The opening sample is observed. Each noise stream has slope at most 2/tau;
    the convex mixture and capacity clipping preserve the corresponding bound.
    Charge the floating-point allowance to one sampling interval so that the
    lower line applies at every later sample and on their linear interpolation.
    """
    sample_roundoff = _captured_power_roundoff_mw(baseline_mw, capacity_mw)
    rate = (
        2 * Fraction(baseline_mw) * Fraction(policy.renewable_fraction) / policy.correlation_seconds
        + sample_roundoff / policy.step_seconds
    )
    return lower(Fraction(opening_mw) - 60 * rate)


def captured_renewable_observation_bounds(
    observed_mw: float | None,
    baseline_mw: float,
    capacity_mw: float,
    observation_second: int,
    duration_seconds: int,
    policy: SecondInputPolicy,
    *,
    previous_observation: tuple[int, float] | None = None,
) -> tuple[Interval, ...]:
    """Bound captured availability at each sample after a current observation.

    The baseline stays constant during the bound, with no execution events.
    The observation uses the same clock as the disturbance knots. The model's
    relative perturbation is affine between knots. A saturated observation
    gives a lower bound on unclipped power and leaves its upper side open.
    Without an observation, the result uses only the declared disturbance range.
    An earlier (clock seconds, MW) observation on the same held baseline can
    constrain the next knot when both measurements are in the same segment.
    """
    return _captured_power_observation_bounds(
        observed_mw,
        baseline_mw,
        capacity_mw,
        observation_second,
        duration_seconds,
        policy,
        policy.renewable_fraction,
        previous_observation,
    )


def captured_load_observation_bounds(
    observed_mw: float | None,
    baseline_mw: float,
    observation_second: int,
    duration_seconds: int,
    policy: SecondInputPolicy,
    *,
    previous_observation: tuple[int, float] | None = None,
) -> tuple[Interval, ...]:
    """Enclose nonnegative captured load in MW on a held background profile.

    Return ordered samples from the observation through the requested duration,
    inclusive, at the policy's stride. Keep the baseline and disturbance policy
    in force throughout the span and use the disturbance clock for the opening.
    An absent observation uses the full disturbance range. Invalid power, a
    duration outside the aligned 0–60 second range, or an inconsistent observed
    load raises ValueError. The optional earlier (clock seconds, MW) observation
    must use the same baseline and observation grid.
    """
    return _captured_power_observation_bounds(
        observed_mw,
        baseline_mw,
        None,
        observation_second,
        duration_seconds,
        policy,
        policy.load_fraction,
        previous_observation,
    )


def _captured_power_observation_bounds(
    observed_mw: float | None,
    baseline_mw: float,
    capacity_mw: float | None,
    observation_second: int,
    duration_seconds: int,
    policy: SecondInputPolicy,
    amplitude: float,
    previous_observation: tuple[int, float] | None,
) -> tuple[Interval, ...]:
    if (
        not isfinite(baseline_mw)
        or baseline_mw < 0
        or (capacity_mw is not None and (not isfinite(capacity_mw) or capacity_mw < 0))
        or type(observation_second) is not int
        or observation_second < 0
        or type(duration_seconds) is not int
        or not 0 <= duration_seconds <= 60
        or duration_seconds % policy.step_seconds
    ):
        raise ValueError("captured observation requires valid power and an aligned control clock")

    nominal = Fraction(baseline_mw)
    capacity = None if capacity_mw is None else Fraction(capacity_mw)
    variation = Fraction(amplitude)
    minimum, maximum = nominal * (1 - variation), nominal * (1 + variation)
    error = _captured_power_roundoff_mw(baseline_mw, capacity_mw)

    def clip(power: Fraction) -> Fraction:
        nonnegative = max(Fraction(0), power)
        return nonnegative if capacity is None else min(capacity, nonnegative)

    def observation_band(power_mw: float) -> tuple[Fraction, Fraction]:
        if (
            not isfinite(power_mw)
            or power_mw < 0
            or (capacity_mw is not None and power_mw > capacity_mw)
        ):
            raise ValueError(
                "captured observation requires valid power and an aligned control clock"
            )
        power = Fraction(power_mw)
        low = max(minimum, power - error)
        saturated = capacity is not None and power + error >= capacity
        high = maximum if saturated else min(maximum, power + error)
        if low > high:
            raise ValueError("power observation lies outside the declared captured disturbance")
        return low, high

    published = Interval(low=lower(clip(minimum - error)), high=upper(clip(maximum + error)))
    sample_count = duration_seconds // policy.step_seconds + 1
    if observed_mw is None:
        if previous_observation is not None:
            raise ValueError("an earlier measurement requires a current observation")
        return (published,) * sample_count

    observed_low, observed_high = observation_band(observed_mw)
    knot = policy.correlation_seconds
    phase = Fraction(observation_second % knot, knot)
    until_knot = knot - observation_second % knot
    next_low, next_high = minimum, maximum
    if phase:
        next_low = max(minimum, (observed_low - (1 - phase) * maximum) / phase)
        next_high = min(maximum, (observed_high - (1 - phase) * minimum) / phase)
    if previous_observation is not None:
        prior_second, prior_mw = previous_observation
        if (
            type(prior_second) is not int
            or not 0 <= prior_second < observation_second
            or (observation_second - prior_second) % policy.step_seconds
        ):
            raise ValueError("earlier measurement must precede the current observation on its grid")
        prior_low, prior_high = observation_band(prior_mw)
        if prior_second // knot == observation_second // knot:
            extension = Fraction(until_knot, observation_second - prior_second)
            next_low = max(next_low, (1 + extension) * observed_low - extension * prior_high)
            next_high = min(next_high, (1 + extension) * observed_high - extension * prior_low)
            if next_low > next_high:
                raise ValueError("power observations conflict within the same disturbance segment")

    opening = Interval(low=observed_mw, high=observed_mw)
    if minimum == maximum:
        return (opening, *((published,) * (sample_count - 1)))
    # Each bound is affine between these knots. Work with the exact slope
    # once per segment and retain the previous outward rounding at samples.
    opening_low_rate = (next_low - observed_low) / until_knot
    opening_high_rate = (next_high - observed_high) / until_knot
    following_low_rate = (minimum - next_low) / knot
    following_high_rate = (maximum - next_high) / knot
    bands = [opening]
    step = policy.step_seconds
    first = range(step, min(duration_seconds, until_knot) + 1, step)
    second = range((len(first) + 1) * step - until_knot, min(duration_seconds - until_knot + 1, knot), step)
    for offsets, lo, hi, lo_rate, hi_rate in (
        (first, observed_low, observed_high, opening_low_rate, opening_high_rate),
        (second, next_low, next_high, following_low_rate, following_high_rate),
    ):
        if offsets:
            lows = affine_power_bounds(lo - error, lo_rate, offsets, capacity, upward=False)
            highs = affine_power_bounds(hi + error, hi_rate, offsets, capacity, upward=True)
            bands.extend(Interval(low=a, high=b) for a, b in zip(lows, highs, strict=True))
    bands.extend((published,) * (sample_count - len(bands)))
    return tuple(bands)


def generate_external_cycle(
    plant: PlantInputs,
    model: DeviceModel,
    buses: tuple[str, ...],
    minute: int,
    *,
    recipe: StudySpec | None = None,
    policy: SecondInputPolicy = SecondInputPolicy(),
    availability_by_id: Mapping[str, tuple[float, ...]] | None = None,
    execution_events: tuple[ExecutionEvent, ...] = (),
    hold_baseline: bool = False,
    record_closing_load: bool = False,
    region: str | None = None,
) -> ExternalCycle:
    """Generate exogenous truth only; never expose its future to control admission.

    Native recipe signals evaluate analytic daily envelopes at each second.
    Captured profiles retain their explicit baseline and add declared native
    variations. Noise is bounded and piecewise linear, with slope <= 2/tau.
    A shared component models correlation; keyed local streams preserve order.
    """
    if recipe is None and plant.native_recipe_json is not None:
        recipe = StudySpec.model_validate_json(plant.native_recipe_json)
    captured = dict(availability_by_id) if availability_by_id is not None else None
    if captured is not None:
        ids = {
            resource.resource_id for resource in model.resources if resource.kind in ("wind", "pv")
        }
        if (
            recipe is not None
            or captured.keys() != ids
            or any(
                len(row) != plant.steps or any(not isfinite(v) or v < 0 for v in row)
                for row in captured.values()
            )
        ):
            raise ValueError("captured renewable series differ from the device or time axis")
    if minute < 0:
        raise ValueError("negative external clock")
    groups = [
        {x.bus_id: x.values for x in group}
        for group in (
            plant.load_p,
            plant.load_q,
            plant.wind_available,
            plant.pv_available,
        )
    ]
    if not set(buses) <= groups[0].keys() or not set(buses) <= groups[1].keys():
        raise ValueError("external load axis missing")
    base_second = int((plant.start.hour * 3600 + plant.start.minute * 60 + plant.start.second))
    loads = {x.bus_id: (i, x) for i, x in enumerate(recipe.loads)} if recipe else {}
    resources = {x.resource_id: (i, x) for i, x in enumerate(recipe.resources)} if recipe else {}

    def interpolate(values: tuple[float, ...], second: int, regime_second: int) -> float:
        if hold_baseline:
            return values[min(regime_second // (plant.step_minutes * 60), len(values) - 1)]
        t = second / (plant.step_minutes * 60)
        k = min(int(t), len(values) - 1)
        f = t - int(t)
        return (1 - f) * values[k] + f * values[min(k + 1, len(values) - 1)]

    def sample(
        second: int, regime_second: int, active: tuple[ExecutionEvent, ...]
    ) -> ExternalSample:
        h = (base_second + second) / 3600
        overrides = {
            channel: (event, amplitude)
            for event in active
            if isinstance(event, RandomExecutionEvent)
            for channel, amplitude in event.amplitudes().items()
        }
        shocks = tuple(e for e in active if isinstance(e, RenewableExecutionEvent))

        def variation(key: str, channel: str, background: float) -> float:
            override = overrides.get(channel)
            schedule, amplitude = override if override is not None else (policy, background)
            return amplitude * (
                policy.common_fraction * _noise(schedule, "common", base_second + second)
                + (1 - policy.common_fraction)
                * _noise(
                    schedule, f"{region}/{channel}/{key}" if region else key, base_second + second
                )
            )

        ps: list[float] = []
        qs: list[float] = []
        for bus in buses:
            if recipe:
                if bus in loads:
                    i, load = loads[bus]
                    p = load.peak_mw * load_shape(h, i)
                    q = p * tan(acos(load.power_factor))
                else:
                    p = q = 0.0
            else:
                p = interpolate(groups[0][bus], second, regime_second)
                q = interpolate(groups[1][bus], second, regime_second)
            factor = 1 + variation(bus, "load_fraction", policy.load_fraction)
            ps.append(p * factor)
            qs.append(q * factor)
        available: list[float] = []
        for r in model.resources:
            if r.kind not in ("wind", "pv"):
                available.append(max(0, r.p.high))
                continue
            channel = "wind_fraction" if r.kind == "wind" else "pv_fraction"
            noise = variation(r.resource_id, channel, policy.renewable_fraction)
            if recipe:
                i, resource = resources[r.resource_id]
                shape = wind_shape(h, i) if r.kind == "wind" else pv_shape(h)
                capacity = resource.p_max_mw
                # Relative PV variation vanishes continuously at sunrise/sunset.
                varied = shape * (1 + noise) if r.kind == "pv" else shape + noise
                power = capacity * max(
                    0,
                    min(1, varied),
                )
            else:
                power = (
                    interpolate(groups[2 if r.kind == "wind" else 3][r.bus], second, regime_second)
                    if captured is None
                    else interpolate(captured[r.resource_id], second, regime_second)
                )
                power *= 1 + noise
                capacity = r.p.high
            if shocks:
                power *= prod(
                    e.magnitude
                    for e in shocks
                    if e.resource_kind == r.kind
                    and (e.device_id is None or e.device_id == r.resource_id)
                )
            available.append(max(0, min(capacity, power)))
        return ExternalSample(
            load_p_mw=tuple(ps), load_q_mvar=tuple(qs), available_mw=tuple(available)
        )

    def events_at(second: int) -> tuple[ExecutionEvent, ...]:
        return tuple(e for e in execution_events if e.start_second <= second < e.end_second)

    end = (minute + 1) * 60
    rows: list[ExternalSample] = []
    event_ids: set[str] = set()
    for second in range(end - 60, end + 1, policy.step_seconds):
        active = events_at(second)
        event_ids.update(e.event_id for e in active)
        rows.append(sample(second, second, active))

    closing_load = None
    if record_closing_load and (
        hold_baseline
        and end % (plant.step_minutes * 60) == 0
        or any(
            isinstance(e, RandomExecutionEvent)
            and e.load_fraction is not None
            and end in (e.start_second, e.end_second)
            for e in execution_events
        )
    ):
        # Select the outgoing regime, but evaluate its continuous signal and
        # noise at the actual endpoint, independently of the sampling stride.
        left = sample(end, end - 1, events_at(end - 1))
        if (left.load_p_mw, left.load_q_mvar) != (rows[-1].load_p_mw, rows[-1].load_q_mvar):
            closing_load = ExternalLoad(load_p_mw=left.load_p_mw, load_q_mvar=left.load_q_mvar)
    raw = recipe.model_dump_json() if recipe else plant.model_dump_json()
    if captured is not None:
        raw = dumps(
            {"plant": plant.model_dump(mode="json"), "availability_by_id": captured}, sort_keys=True
        )
    if execution_events:
        raw = dumps(
            {
                "baseline": raw,
                "hold_baseline": hold_baseline,
                "execution_events": [event.model_dump(mode="json") for event in execution_events],
            },
            sort_keys=True,
        )
    if region is not None:
        raw = dumps({"baseline": raw, "noise_region": region}, sort_keys=True)
    return ExternalCycle(
        version="external-cycle-v1" if policy.step_seconds == 1 else "external-cycle-v2",
        start_second=minute * 60,
        bus_ids=buses,
        resource_ids=tuple(r.resource_id for r in model.resources),
        policy=policy,
        source="native_recipe" if recipe else "captured_profile_with_native_variation",
        source_sha256=sha256(raw.encode()).hexdigest(),
        samples=tuple(rows),
        closing_load=closing_load,
        event_ids=tuple(sorted(event_ids)),
    )
