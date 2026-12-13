"""Energy feedback for lagged endpoints and linear PCS paths, including braking."""

from fractions import Fraction as F
from math import ulp

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.kernel.intervals import Interval
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    device_response,
    linear_storage_energy,
    propagate_device_command,
    tube_hull,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceModel,
    DeviceState,
    MultiDeviceBox,
    MultiDeviceModel,
    MultiDeviceState,
    StorageEnergyParameters,
    TubeBox,
    TubeCommand,
    TubeState,
)

from .application_safe_command import approach_device_command
from .contracts_energy_policy import EnergyReturnPolicy
from .contracts_policy import MultiDevicePolicyTransition, PolicyTransition


def _storage(
    model: DeviceModel, resource_id: str | None = None
) -> tuple[int, str, StorageEnergyParameters]:
    devices = [
        (i, r.resource_id)
        for i, r in enumerate(model.resources)
        if r.kind == "storage" and resource_id in (None, r.resource_id)
    ]
    if len(devices) != 1:
        raise ValueError("energy return requires one declared PCS")
    i, key = devices[0]
    energy = (
        next(s for s in model.storages if s.resource_id == key)
        if isinstance(model, MultiDeviceModel)
        else model
    )
    return (
        i,
        key,
        StorageEnergyParameters(model.step_minutes, energy.eta_charge, energy.eta_discharge),
    )


def energy_return_command(
    model: DeviceModel,
    state: DeviceState,
    policy: EnergyReturnPolicy,
    *,
    resource_id: str | None = None,
    include_braking_step: bool = True,
) -> TubeCommand:
    """Target energy at the requested endpoint, including the usual braking step by default.

    Invert the signed integral (also across zero), then bound the command.
    Capability and ramp admissibility remain the certificate's responsibility.
    """
    i, key, parameters = _storage(model, resource_id)
    r = model.resources[i]
    a = F(state.p_mw[i])
    alpha = F(r.alpha_p)
    low = max(r.p.low, -policy.charge_limit_mw)
    high = min(r.p.high, policy.discharge_limit_mw)
    energy = state.energy_mwh if isinstance(state, TubeState) else state.storage_energy_mwh[key]
    target = F(policy.target_mwh) - F(energy)

    def change(command: float) -> F:
        b = (1 - alpha) * a + alpha * F(command)
        delta = linear_storage_energy(a, b, parameters)
        return delta + linear_storage_energy(b, F(0), parameters) if include_braking_step else delta

    # The composed energy change decreases monotonically with the command.
    if policy.brake:
        power = min(high, max(low, float(-(1 - alpha) * a / alpha)))
    elif target >= change(low):
        power = low
    elif target <= change(high):
        power = high
    else:
        for _ in range(64):
            middle = (low + high) / 2
            if middle == low or middle == high:
                break
            if change(middle) > target:
                low = middle
            else:
                high = middle
        power = (low + high) / 2
    ps = list(policy.base.p_mw)
    ps[i] = power
    return policy.base.model_copy(update={"p_mw": tuple(ps)})


def adjust_energy_checkpoint(
    model: DeviceModel,
    next_model: DeviceModel,
    state: DeviceState,
    command: TubeCommand,
    bounds: dict[str, tuple[float, float]],
) -> TubeCommand:
    """Construct a correction for the next boundary. Admission still requires the safety controller."""
    if not bounds:
        return command
    predicted = propagate_device_command(model, state, command)
    if not isinstance(predicted, MultiDeviceState):
        raise ValueError("energy checkpoints require individually identified storage")
    adjusted = command
    for resource in model.resources:
        key = resource.resource_id
        if key not in bounds:
            continue
        low, high = bounds[key]
        if low <= predicted.storage_energy_mwh[key] <= high:
            continue
        policy = EnergyReturnPolicy(
            base=adjusted,
            target_mwh=(low + high) / 2,
            charge_limit_mw=max(0.0, -resource.p.low),
            discharge_limit_mw=max(0.0, resource.p.high),
        )
        adjusted = energy_return_command(
            model, state, policy, resource_id=key, include_braking_step=False
        )
    return (
        approach_device_command(model, state, adjusted, next_model=next_model)
        if adjusted != command
        else command
    )


def certify_energy_return(
    model: DeviceModel, source: DeviceBox, policy: EnergyReturnPolicy
) -> PolicyTransition | MultiDevicePolicyTransition:
    """Enclose all feedback commands and retain energy/state dependence.

    With or without command saturation, final energy is increasing in initial
    energy and decreasing in initial PCS power. On the unsaturated branch it
    equals target minus the braking integral. Corner energy evaluations thus
    bound the complete graph; floating command and settling errors are added.
    """
    validate_device_box(model, source)
    i, key, parameters = _storage(model)
    r = model.resources[i]
    commands: list[TubeCommand] = []
    energies: list[F] = []
    actual_endpoints: list[float] = []
    bounds = source.energy_mwh if isinstance(source, TubeBox) else source.storage_energy_mwh[key]
    for energy in (bounds.low, bounds.high):
        for power in (source.p_mw[i].low, source.p_mw[i].high):
            ps = tuple(power if j == i else p.low for j, p in enumerate(source.p_mw))
            qs = tuple(q.low for q in source.q_mvar)
            state = (
                TubeState(p_mw=ps, q_mvar=qs, energy_mwh=energy)
                if isinstance(source, TubeBox)
                else MultiDeviceState(p_mw=ps, q_mvar=qs, storage_energy_mwh={key: energy})
            )
            command = energy_return_command(model, state, policy)
            commands.append(command)
            b = (1 - F(r.alpha_p)) * F(power) + F(r.alpha_p) * F(command.p_mw[i])
            actual_endpoints.append(
                float(
                    device_response(
                        F(power),
                        command.p_mw[i],
                        r.alpha_p,
                        min(1e-12, model.settling_resolution),
                    )
                )
            )
            energies.append(F(energy) + linear_storage_energy(F(power), b, parameters))
    # The command is monotone in E and anti-monotone in initial P. Certify the
    # two command extremes on the full source box, including every ramp limit.
    extremes = (
        min(commands, key=lambda c: c.p_mw[i]),
        max(commands, key=lambda c: c.p_mw[i]),
    )
    transitions = [certify_device_transition(model, source, c) for c in extremes]
    endpoint = tube_hull(transitions[0].endpoint, transitions[1].endpoint)
    path = tube_hull(transitions[0].path, transitions[1].path)
    scale = max(abs(c.p_mw[i]) for c in commands)
    rounding = (
        (F(1e-12) + 16 * F(ulp(scale))) * F(model.step_minutes) / (60 * F(parameters.eta_discharge))
    )
    energy_end = Interval(low=lower(min(energies) - rounding), high=upper(max(energies) + rounding))
    endpoint = endpoint.model_copy(
        update=(
            {"energy_mwh": energy_end}
            if isinstance(endpoint, TubeBox)
            else {"storage_energy_mwh": {key: energy_end}}
        )
    )
    if policy.brake:
        ps = list(endpoint.p_mw)
        ps[i] = Interval(low=min(actual_endpoints), high=max(actual_endpoints))
        endpoint = endpoint.model_copy(update={"p_mw": tuple(ps)})
    validate_device_box(model, endpoint)
    if isinstance(endpoint, MultiDeviceBox) and isinstance(path, MultiDeviceBox):
        return MultiDevicePolicyTransition(endpoint=endpoint, path=path)
    if isinstance(endpoint, TubeBox) and isinstance(path, TubeBox):
        return PolicyTransition(endpoint=endpoint, path=path)
    raise ValueError("energy return has inconsistent state axes")
