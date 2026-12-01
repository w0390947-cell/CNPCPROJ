"""Counter-based bounded correlated signals, independent of integration step."""

from hashlib import sha256
from collections.abc import Mapping
from json import dumps
from math import acos, isfinite, prod, tan

from oilfield_energy.modules.control.contracts import PlantInputs
from oilfield_energy.modules.resources.contracts import DeviceModel
from .contracts import StudySpec
from .domain import load_shape, wind_shape, pv_shape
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


def _noise(policy: DisturbanceSettings | RandomExecutionEvent, key: str, second: int) -> float:
    k, remainder = divmod(second, policy.correlation_seconds)

    def value(index: int) -> float:
        digest = sha256(f"{policy.seed}:{key}:{index}".encode()).digest()
        return int.from_bytes(digest[:8], "big") / (2**64 - 1) * 2 - 1

    f = remainder / policy.correlation_seconds
    return (1 - f) * value(k) + f * value(k + 1)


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
        ids = {resource.resource_id for resource in model.resources if resource.kind in ("wind", "pv")}
        if recipe is not None or captured.keys() != ids or any(
            len(row) != plant.steps or any(not isfinite(v) or v < 0 for v in row)
            for row in captured.values()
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
    base_second = int(
        (plant.start.hour * 3600 + plant.start.minute * 60 + plant.start.second)
    )
    loads = {x.bus_id: (i, x) for i, x in enumerate(recipe.loads)} if recipe else {}
    resources = (
        {x.resource_id: (i, x) for i, x in enumerate(recipe.resources)}
        if recipe
        else {}
    )

    def interpolate(values: tuple[float, ...], second: int, regime_second: int) -> float:
        if hold_baseline:
            return values[min(regime_second // (plant.step_minutes * 60), len(values) - 1)]
        t = second / (plant.step_minutes * 60)
        k = min(int(t), len(values) - 1)
        f = t - int(t)
        return (1 - f) * values[k] + f * values[min(k + 1, len(values) - 1)]

    def sample(second: int, regime_second: int, active: tuple[ExecutionEvent, ...]) -> ExternalSample:
        h = (base_second + second) / 3600
        overrides = {
            channel: (event, amplitude)
            for event in active if isinstance(event, RandomExecutionEvent)
            for channel, amplitude in event.amplitudes().items()
        }
        shocks = tuple(e for e in active if isinstance(e, RenewableExecutionEvent))

        def variation(key: str, channel: str, background: float) -> float:
            override = overrides.get(channel)
            schedule, amplitude = override if override is not None else (policy, background)
            return amplitude * (
                policy.common_fraction * _noise(schedule, "common", base_second + second)
                + (1 - policy.common_fraction)
                * _noise(schedule, f"{region}/{channel}/{key}" if region else key, base_second + second)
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
                    if captured is None else interpolate(captured[r.resource_id], second, regime_second)
                )
                power *= 1 + noise
                capacity = r.p.high
            if shocks:
                power *= prod(
                    e.magnitude for e in shocks
                    if e.resource_kind == r.kind and (e.device_id is None or e.device_id == r.resource_id)
                )
            available.append(max(0, min(capacity, power)))
        return ExternalSample(load_p_mw=tuple(ps), load_q_mvar=tuple(qs), available_mw=tuple(available))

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
        hold_baseline and end % (plant.step_minutes * 60) == 0
        or any(isinstance(e, RandomExecutionEvent) and e.load_fraction is not None
               and end in (e.start_second, e.end_second) for e in execution_events)
    ):
        # Select the outgoing regime, but evaluate its continuous signal and
        # noise at the actual endpoint, independently of the sampling stride.
        left = sample(end, end - 1, events_at(end - 1))
        if (left.load_p_mw, left.load_q_mvar) != (rows[-1].load_p_mw, rows[-1].load_q_mvar):
            closing_load = ExternalLoad(load_p_mw=left.load_p_mw, load_q_mvar=left.load_q_mvar)
    raw = recipe.model_dump_json() if recipe else plant.model_dump_json()
    if captured is not None:
        raw = dumps({"plant": plant.model_dump(mode="json"), "availability_by_id": captured}, sort_keys=True)
    if execution_events:
        raw = dumps({
            "baseline": raw,
            "hold_baseline": hold_baseline,
            "execution_events": [event.model_dump(mode="json") for event in execution_events],
        }, sort_keys=True)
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
