"""Shared device physics: lagged endpoints, linear paths and energy envelopes."""

from fractions import Fraction as F
from functools import lru_cache
from math import ulp
from typing import overload

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.kernel.intervals import Interval

from ..contracts import (
    DeviceBox,
    DeviceModel,
    DeviceState,
    DeviceTransition,
    EnergyModel,
    MultiDeviceBox,
    MultiDeviceModel,
    MultiDeviceState,
    MultiDeviceTransition,
    StorageEnergyParameters,
    TubeBox,
    TubeCommand,
    TubeDeviceModel,
    TubeResource,
    TubeState,
    TubeTransition,
)
from .storage_energy import (
    linear_power_means as linear_power_means,
)
from .storage_energy import (
    linear_storage_energy as linear_storage_energy,
)
from .storage_energy import (
    linear_storage_extrema,
)


def _point(value: float) -> Interval:
    return Interval(low=value, high=value)


@overload
def point_box(state: TubeState) -> TubeBox: ...


@overload
def point_box(state: MultiDeviceState) -> MultiDeviceBox: ...


def point_box(state: DeviceState) -> DeviceBox:
    p, q = tuple(map(_point, state.p_mw)), tuple(map(_point, state.q_mvar))
    if isinstance(state, TubeState):
        return TubeBox(p_mw=p, q_mvar=q, energy_mwh=_point(state.energy_mwh))
    return MultiDeviceBox(
        p_mw=p,
        q_mvar=q,
        storage_energy_mwh={key: _point(value) for key, value in state.storage_energy_mwh.items()},
    )


def tube_contains(box: DeviceBox, state: DeviceState) -> bool:
    if isinstance(box, TubeBox) and isinstance(state, TubeState):
        energy_ok = box.energy_mwh.contains(state.energy_mwh)
    elif isinstance(box, MultiDeviceBox) and isinstance(state, MultiDeviceState):
        a, b = box.storage_energy_mwh, state.storage_energy_mwh
        energy_ok = a.keys() == b.keys() and all(a[key].contains(value) for key, value in b.items())
    else:
        return False
    return (
        energy_ok
        and len(box.p_mw) == len(state.p_mw)
        and len(box.q_mvar) == len(state.q_mvar)
        and all(x.contains(v) for x, v in zip(box.p_mw, state.p_mw, strict=True))
        and all(x.contains(v) for x, v in zip(box.q_mvar, state.q_mvar, strict=True))
    )


def tube_hull(first: DeviceBox, second: DeviceBox) -> DeviceBox:
    def hull(a: Interval, b: Interval) -> Interval:
        return Interval(low=min(a.low, b.low), high=max(a.high, b.high))

    p = tuple(hull(a, b) for a, b in zip(first.p_mw, second.p_mw, strict=True))
    q = tuple(hull(a, b) for a, b in zip(first.q_mvar, second.q_mvar, strict=True))
    if isinstance(first, TubeBox) and isinstance(second, TubeBox):
        return TubeBox(p_mw=p, q_mvar=q, energy_mwh=hull(first.energy_mwh, second.energy_mwh))
    if isinstance(first, MultiDeviceBox) and isinstance(second, MultiDeviceBox):
        a, b = first.storage_energy_mwh, second.storage_energy_mwh
        if a.keys() == b.keys():
            return MultiDeviceBox(
                p_mw=p,
                q_mvar=q,
                storage_energy_mwh={key: hull(a[key], b[key]) for key in a},
            )
    raise ValueError("energy axes differ")


@lru_cache(maxsize=8192)
def _within_rating(
    p_peak: float, q_peak: float, rating: float, p_floor: float, ratio: float | None
) -> bool:
    """Cache only the exact capability inequality, independent of device identity."""
    pm, qm = F(p_peak), F(q_peak)
    return pm**2 + qm**2 <= F(rating) ** 2 and (
        ratio is None or qm <= F(ratio) * F(p_floor)
    )


def validate_resource_box(r: TubeResource, p: Interval, q: Interval) -> None:
    if (
        p.low < r.p.low
        or p.high > r.p.high
        or q.low < r.q.low
        or q.high > r.q.high
        or not _within_rating(
            max(abs(p.low), abs(p.high)), max(abs(q.low), abs(q.high)),
            r.s_mva, max(0.0, p.low), r.q_over_p,
        )
    ):
        raise ValueError(f"device path capability: {r.resource_id}")


def validate_device_box(model: DeviceModel, box: DeviceBox) -> None:
    if len(box.p_mw) != len(model.resources) or len(box.q_mvar) != len(model.resources):
        raise ValueError("tube resource axis differs")
    check_energy(model, box)
    for r, p, q in zip(model.resources, box.p_mw, box.q_mvar, strict=True):
        validate_resource_box(r, p, q)


def check_energy(model: DeviceModel, box: DeviceBox) -> None:
    if isinstance(model, TubeDeviceModel) and isinstance(box, TubeBox):
        if box.energy_mwh.low < model.energy_mwh.low or box.energy_mwh.high > model.energy_mwh.high:
            raise ValueError("storage energy envelope")
        return
    if not isinstance(model, MultiDeviceModel) or not isinstance(box, MultiDeviceBox):
        raise ValueError("storage energy representation differs from the declared model")
    bounds = {s.resource_id: s.energy_mwh for s in model.storages}
    if box.storage_energy_mwh.keys() != bounds.keys():
        raise ValueError("storage energy axes differ")
    for key, value in box.storage_energy_mwh.items():
        if value.low < bounds[key].low or value.high > bounds[key].high:
            raise ValueError("storage energy envelope: " + key)


def storage_integrals(
    model: DeviceModel,
) -> dict[str, tuple[int, StorageEnergyParameters]]:
    """Bind the signed-power model to each installed PCS and its efficiency."""
    indices = {r.resource_id: i for i, r in enumerate(model.resources) if r.kind == "storage"}
    if isinstance(model, TubeDeviceModel):
        (key,) = indices
        return {
            key: (
                indices[key],
                StorageEnergyParameters(model.step_minutes, model.eta_charge, model.eta_discharge),
            )
        }
    return {
        s.resource_id: (
            indices[s.resource_id],
            StorageEnergyParameters(model.step_minutes, s.eta_charge, s.eta_discharge),
        )
        for s in model.storages
    }


def active_settling_resolution(model: DeviceModel, resource: TubeResource) -> float:
    return (
        min(1e-12, model.settling_resolution)
        if resource.kind == "storage"
        else model.settling_resolution
    )


def device_response(value: F, target: float, alpha: float, resolution: float) -> F:
    u = F(target)
    if value == u or alpha == 1.0:
        return u
    residual = (value - u) * (1 - F(alpha))
    return u if abs(residual) <= F(resolution) else u + residual


def response_image(interval: Interval, target: float, alpha: float, resolution: float) -> Interval:
    lo = device_response(F(interval.low), target, alpha, resolution)
    hi = lo if interval.low == interval.high else device_response(
        F(interval.high), target, alpha, resolution
    )
    return Interval(low=lower(lo), high=upper(hi))


def _response_movement_bound(
    interval: Interval, target: float, alpha: float, resolution: float, image: Interval
) -> F:
    """Bound |response(p,u)-p| with the SAME p, including settling and rounding.

    Outside the settling interval the displacement is alpha*(u-p); inside
    it is u-p. Endpoints and the clipped settling boundaries cover both
    linear pieces. Independent source/image extrema would invent transitions
    between different initial states and can reject a valid common return.
    """
    lo = F(interval.low)
    if interval.low == interval.high:
        # Preserve the existing outward-rounded singleton check exactly.
        return max(abs(F(image.low) - lo), abs(F(image.high) - lo))
    hi, a, u = F(interval.high), F(alpha), F(target)
    if a == 1:
        return max(abs(u - lo), abs(u - hi))
    radius = F(resolution) / (1 - a)
    left, right = max(lo, u - radius), min(hi, u + radius)
    bound = max(abs(u - left), abs(u - right)) if left <= right else F(0)
    outside = tuple(x for x in (lo, hi) if abs(x - u) > radius)
    if outside:
        exact = max(a * abs(u - x) for x in outside)
        # The actual executor converts the rational endpoint to binary64.
        # One ulp at the largest image magnitude safely bounds rounding also
        # at interior states; the settling branch returns the exact float u.
        magnitude = max(abs(float(device_response(x, target, alpha, resolution))) for x in (lo, hi))
        bound = max(bound, exact + F(ulp(magnitude)))
    # Both bounds are sufficient. Keeping the smaller one also preserves old
    # positive certificates in tiny boxes where a uniform ulp allowance alone
    # can exceed the original directed endpoint enclosure.
    independent = max(abs(F(image.high) - lo), abs(hi - F(image.low)))
    return min(bound, independent)


def enclose_linear_energy(
    model: TubeDeviceModel, source: TubeBox, endpoints: tuple[Interval, ...]
) -> tuple[Interval, Interval]:
    """Monotonicity in both power endpoints encloses every partial integral."""
    i = next(i for i, r in enumerate(model.resources) if r.kind == "storage")
    return _enclose_energy(source.energy_mwh, source.p_mw[i], endpoints[i], model)


def _enclose_energy(
    energy: Interval, start: Interval, end: Interval, model: EnergyModel
) -> tuple[Interval, Interval]:
    low_a, high_a = F(start.low), F(start.high)
    low_b, high_b = F(end.low), F(end.high)
    endpoint = Interval(
        low=lower(F(energy.low) + linear_storage_energy(high_a, high_b, model)),
        high=upper(F(energy.high) + linear_storage_energy(low_a, low_b, model)),
    )
    path = Interval(
        low=lower(F(energy.low) + linear_storage_extrema(high_a, high_b, model)[0]),
        high=upper(F(energy.high) + linear_storage_extrema(low_a, low_b, model)[1]),
    )
    return endpoint, path


def certify_device_transition(
    model: DeviceModel, box: DeviceBox, command: TubeCommand
) -> DeviceTransition:
    return _checked_transition(model, box, command, check_internal_energy=True)


def check_device_endpoint_transition(
    model: DeviceModel, box: DeviceBox, command: TubeCommand
) -> DeviceTransition:
    """Offline A2 node-only energy check; returned path is NOT a safety certificate."""
    return _checked_transition(model, box, command, check_internal_energy=False)


def _checked_transition(
    model: DeviceModel,
    box: DeviceBox,
    command: TubeCommand,
    *,
    check_internal_energy: bool,
) -> DeviceTransition:
    if model.version not in ("cluster-device-v1", "unified-multi-device-v1"):
        raise ValueError("device proof requires its declared response/energy model")
    validate_device_box(model, box)
    if len(command.p_mw) != len(model.resources) or len(command.q_mvar) != len(model.resources):
        raise ValueError("command identity axis differs")
    target = box.model_copy(
        update={
            "p_mw": tuple(map(_point, command.p_mw)),
            "q_mvar": tuple(map(_point, command.q_mvar)),
        }
    )
    validate_device_box(model, target)
    ps = tuple(
        response_image(
            p,
            u,
            r.alpha_p,
            active_settling_resolution(model, r),
        )
        for r, p, u in zip(model.resources, box.p_mw, command.p_mw, strict=True)
    )
    qs = tuple(
        response_image(q, u, model.alpha_q, model.settling_resolution)
        for q, u in zip(box.q_mvar, command.q_mvar, strict=True)
    )
    for r, p, u, image in zip(model.resources, box.p_mw, command.p_mw, ps, strict=True):
        resolution = active_settling_resolution(model, r)
        if _response_movement_bound(p, u, r.alpha_p, resolution, image) > F(r.ramp_p_mw):
            raise ValueError("cluster P movement exceeds cycle budget: " + r.resource_id)
    if sum(
        (
            _response_movement_bound(q, u, model.alpha_q, model.settling_resolution, image)
            for q, u, image in zip(box.q_mvar, command.q_mvar, qs, strict=True)
        ),
        F(0),
    ) > F(model.aggregate_q_ramp_mvar):
        raise ValueError("Q aggregate response exceeds cycle budget")
    endpoint, path = enclose_device_path(
        model, box, ps, qs, check_internal_energy=check_internal_energy
    )
    if isinstance(box, TubeBox):
        assert isinstance(endpoint, TubeBox) and isinstance(path, TubeBox)
        return TubeTransition(initial=box, command=command, endpoint=endpoint, path=path)
    assert isinstance(endpoint, MultiDeviceBox) and isinstance(path, MultiDeviceBox)
    return MultiDeviceTransition(initial=box, command=command, endpoint=endpoint, path=path)


def enclose_device_path(
    model: DeviceModel,
    box: DeviceBox,
    ps: tuple[Interval, ...],
    qs: tuple[Interval, ...],
    *,
    check_internal_energy: bool = True,
) -> tuple[DeviceBox, DeviceBox]:
    """Enclose the path given already-certified initial and endpoint P/Q boxes."""
    if isinstance(model, TubeDeviceModel) and isinstance(box, TubeBox):
        energy, path_energy = enclose_linear_energy(model, box, ps)
        endpoint = TubeBox(p_mw=ps, q_mvar=qs, energy_mwh=energy)
        path = tube_hull(box, endpoint).model_copy(update={"energy_mwh": path_energy})
    elif isinstance(model, MultiDeviceModel) and isinstance(box, MultiDeviceBox):
        envelopes = {
            key: _enclose_energy(box.storage_energy_mwh[key], box.p_mw[i], ps[i], parameters)
            for key, (i, parameters) in storage_integrals(model).items()
        }
        endpoint = MultiDeviceBox(
            p_mw=ps,
            q_mvar=qs,
            storage_energy_mwh={key: pair[0] for key, pair in envelopes.items()},
        )
        path = tube_hull(box, endpoint).model_copy(
            update={"storage_energy_mwh": {key: pair[1] for key, pair in envelopes.items()}}
        )
    else:
        raise ValueError("storage energy representation differs from the declared model")
    validate_device_box(model, endpoint)
    for resource, power in zip(model.resources, endpoint.p_mw, strict=True):
        if resource.endpoint_p_max_mw is not None and power.high > resource.endpoint_p_max_mw:
            raise ValueError(
                "renewable endpoint exceeds the opening availability envelope: "
                + resource.resource_id
            )
    # Every channel shares the linear interpolation parameter. Convex device
    # capability follows from the source and endpoint checks; a rectangular
    # hull would discard this correlation. Energy needs an interior bound.
    if check_internal_energy:
        check_energy(model, path)
    return endpoint, path


def midpoint_state(box: DeviceBox) -> DeviceState:
    p = tuple((v.low + v.high) / 2 for v in box.p_mw)
    q = tuple((v.low + v.high) / 2 for v in box.q_mvar)
    if isinstance(box, TubeBox):
        return TubeState(
            p_mw=p, q_mvar=q, energy_mwh=(box.energy_mwh.low + box.energy_mwh.high) / 2
        )
    return MultiDeviceState(
        p_mw=p,
        q_mvar=q,
        storage_energy_mwh={key: (v.low + v.high) / 2 for key, v in box.storage_energy_mwh.items()},
    )


def execute_tube_command(
    model: DeviceModel, state: DeviceState, command: TubeCommand
) -> DeviceState:
    certify_device_transition(model, point_box(state), command)
    return propagate_device_command(model, state, command)


@overload
def propagate_device_command(
    model: TubeDeviceModel, state: TubeState, command: TubeCommand
) -> TubeState: ...


@overload
def propagate_device_command(
    model: MultiDeviceModel, state: MultiDeviceState, command: TubeCommand
) -> MultiDeviceState: ...


@overload
def propagate_device_command(
    model: DeviceModel, state: DeviceState, command: TubeCommand
) -> DeviceState: ...


def propagate_device_command(
    model: DeviceModel, state: DeviceState, command: TubeCommand
) -> DeviceState:
    """Offline object propagation, including unsafe states; grants no permission.

    Uses the same response and energy law as execute_tube_command. Bounds are
    deliberately assessed separately so a failed controller cannot stop time or
    clip away a violation. This is not a physical protection/limiting model.
    """
    if model.version not in ("cluster-device-v1", "unified-multi-device-v1") or any(
        len(axis) != len(model.resources)
        for axis in (state.p_mw, state.q_mvar, command.p_mw, command.q_mvar)
    ):
        raise ValueError("offline propagation requires the declared model and axes")
    ps = tuple(
        float(
            device_response(
                F(p),
                u,
                r.alpha_p,
                active_settling_resolution(model, r),
            )
        )
        for r, p, u in zip(model.resources, state.p_mw, command.p_mw, strict=True)
    )
    qs = tuple(
        float(device_response(F(q), u, model.alpha_q, model.settling_resolution))
        for q, u in zip(state.q_mvar, command.q_mvar, strict=True)
    )
    return state_on_path(model, state, tuple(map(F, ps)), tuple(map(F, qs)), F(1))


def state_on_path(
    model: DeviceModel,
    initial: DeviceState,
    p: tuple[F, ...],
    q: tuple[F, ...],
    fraction: F,
) -> DeviceState:
    """Integrate along the actual linear path for the specified fraction of a cycle."""
    ps, qs = tuple(map(float, p)), tuple(map(float, q))
    if isinstance(model, TubeDeviceModel) and isinstance(initial, TubeState):
        i = next(i for i, r in enumerate(model.resources) if r.kind == "storage")
        energy = F(initial.energy_mwh) + fraction * linear_storage_energy(
            F(initial.p_mw[i]), p[i], model
        )
        return TubeState(p_mw=ps, q_mvar=qs, energy_mwh=float(energy))
    if not isinstance(model, MultiDeviceModel) or not isinstance(initial, MultiDeviceState):
        raise ValueError("storage energy representation differs from the declared model")
    energies = initial.storage_energy_mwh
    axis = storage_integrals(model)
    if energies.keys() != axis.keys():
        raise ValueError("storage energy axes differ")
    return MultiDeviceState(
        p_mw=ps,
        q_mvar=qs,
        storage_energy_mwh={
            key: float(
                F(energies[key])
                + fraction * linear_storage_energy(F(initial.p_mw[i]), p[i], parameters)
            )
            for key, (i, parameters) in axis.items()
        },
    )
