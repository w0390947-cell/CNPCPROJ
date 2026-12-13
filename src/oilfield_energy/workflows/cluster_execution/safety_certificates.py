"""Constructive joint safety induction: certified prefix, return, invariant set.

All quantifiers are over the frozen declared disturbance domain. A failed
construction is unproven, never evidence that the physical problem has no solution.
"""

# pyright: strict
from collections.abc import Callable
from hashlib import sha256
from math import sqrt
from typing import Protocol, TypeVar

from oilfield_energy.modules.control.api import (
    approach_device_command,
    certify_cluster_device_transition,
)
from oilfield_energy.modules.power_flow.contracts import (
    NetworkEnvelopeFailure,
    PowerFactorEnvelopeFailure,
    PowerInterval,
)
from oilfield_energy.modules.resources.api import (
    midpoint_state,
    point_box,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    MultiDeviceBox,
    MultiDeviceModel,
    TubeBox,
    TubeCommand,
    TubeDeviceModel,
)

from .contracts_safety import (
    ClusterContinuation,
    ClusterRegionDomain,
    ClusterSafetyDomain,
    JointPathCertificate,
)
from .safety_network import (
    NetworkCertificateCache,
    certify_joint_affine_transitions,
    certify_joint_boxes,
    certify_regional_receiving,
    model_at,
)
from .safety_reserve import certify_state_reserve, energy_band


def certify_physical_step(
    domain: ClusterSafetyDomain,
    boxes: tuple[DeviceBox, ...],
    commands: tuple[TubeCommand, ...],
    minute: int,
    *,
    network_verifier: NetworkCertificateCache | None = None,
) -> JointPathCertificate:
    if len(boxes) != len(domain.regions) or len(commands) != len(boxes):
        raise ValueError("joint command region axis differs")
    transitions = tuple(
        certify_cluster_device_transition(model_at(r, minute), box, u)
        for r, box, u in zip(domain.regions, boxes, commands, strict=True)
    )
    endpoints = tuple(t.endpoint for t in transitions)
    for r, box in zip(domain.regions, endpoints, strict=True):
        validate_device_box(model_at(r, minute + 1), box)
    paths = tuple(t.path for t in transitions)
    try:
        networks, p, q = (network_verifier or certify_joint_boxes)(domain, paths, minute)
    except (PowerFactorEnvelopeFailure, NetworkEnvelopeFailure) as failure:
        policy = domain.policy
        if not policy.finite_affine_ac or (
            isinstance(failure, NetworkEnvelopeFailure) and not policy.finite_affine_ac_bisections
        ):
            raise
        # The reduced aggregate width depends on these endpoints, not on the
        # rectangular P/Q path boxes used as the network cache's keys.
        networks, p, q = certify_joint_affine_transitions(domain, transitions, minute)
    return JointPathCertificate(
        minute=minute,
        endpoints=endpoints,
        paths=paths,
        networks=networks,
        pcc_p_mw=p,
        pcc_q_mvar=q,
        parent_receiving_branches_by_region={
            region.region: region.required_parent_receiving_branches
            for region in domain.regions if region.required_parent_receiving_branches
        },
        receiving_lower_mw_by_region={
            region.region: (
                network_verifier.receiving(i, transition, minute, certificate)
                if network_verifier is not None
                else certify_regional_receiving(region, transition, minute, certificate)
            )
            for i, (region, transition, certificate) in enumerate(zip(domain.regions, transitions, networks, strict=True))
            if region.receiving_scope
        },
    )


def certify_step(
    domain: ClusterSafetyDomain,
    boxes: tuple[DeviceBox, ...],
    commands: tuple[TubeCommand, ...],
    minute: int,
) -> JointPathCertificate:
    """Historical v6 rule; research baselines use the separate physical check."""
    step = certify_physical_step(domain, boxes, commands, minute)
    if domain.reserve_policy is not None and minute + 1 >= min(
        r.recovery_deadline_minute for r in domain.regions
    ):
        reserve = certify_state_reserve(domain, step.endpoints, minute + 1)
        if reserve is None or reserve.status != "certified":
            raise ValueError(
                "original reserve deadline/continuation unproven: "
                + (reserve.reason if reserve else "missing")
            )
    return step


def terminal_boxes(
    domain: ClusterSafetyDomain, commands: tuple[TubeCommand, ...]
) -> tuple[DeviceBox, ...]:
    boxes: list[DeviceBox] = []
    for i, (region, command) in enumerate(zip(domain.regions, commands, strict=True)):
        p = tuple(PowerInterval(low=value, high=value) for value in command.p_mw)
        q = tuple(PowerInterval(low=value, high=value) for value in command.q_mvar)
        if isinstance(region.devices, MultiDeviceModel):
            boxes.append(MultiDeviceBox(
                p_mw=p, q_mvar=q,
                storage_energy_mwh={s.resource_id: s.energy_mwh for s in region.devices.storages},
            ))
        else:
            boxes.append(TubeBox(p_mw=p, q_mvar=q, energy_mwh=energy_band(domain, i)))
    return tuple(boxes)


class TerminalCertificateCache:
    """One caller-owned terminal proof, reusable only for the same frozen domain.

    This is an invocation-local optimization, not persisted evidence. Domain
    object identity (not its user-supplied context_id) and exact commands must
    match. A replaced domain, even with the same ID, is independently checked.
    Failed checks are never cached. No state or task certificate is cached here.
    """

    def __init__(self) -> None:
        self._domain: ClusterSafetyDomain | None = None
        self._commands: tuple[TubeCommand, ...] = ()
        self._digest = ""

    def __call__(self, domain: ClusterSafetyDomain, commands: tuple[TubeCommand, ...]) -> str:
        if domain is self._domain and commands == self._commands:
            return self._digest
        digest = certify_terminal(domain, commands)
        self._domain, self._commands, self._digest = domain, commands, digest
        return digest


def certify_terminal(domain: ClusterSafetyDomain, commands: tuple[TubeCommand, ...]) -> str:
    boxes = terminal_boxes(domain, commands)
    if any(
        u.p_mw[i] != 0
        for r, u in zip(domain.regions, commands, strict=True)
        for i, resource in enumerate(r.devices.resources)
        if resource.kind == "storage"
    ):
        raise ValueError("finite storage cannot sustain nonzero terminal active power")
    digest = sha256(domain.context_id.encode())
    seen: set[str] = set()
    for k in range(len(domain.regions[0].forecasts)):
        identity = "".join(r.forecasts[k].model_dump_json() for r in domain.regions)
        # Reserve covers the next full support tail as well as this minute.
        duration = domain.reserve_policy.support_minutes + 1 if domain.reserve_policy else 0
        identity += "".join(
            r.forecasts[min(k + j, len(r.forecasts) - 1)].model_dump_json()
            for r in domain.regions
            for j in range(1, duration + 1)
        )
        if identity in seen:
            continue
        seen.add(identity)
        step = certify_step(domain, boxes, commands, k)
        if step.endpoints != boxes:
            raise ValueError("joint terminal set is not invariant")
        reserve = certify_state_reserve(domain, boxes, k)
        if reserve is not None and reserve.status != "certified":
            raise ValueError("terminal reserve unproven: " + reserve.reason)
        digest.update(step.model_dump_json().encode())
    return digest.hexdigest()


def construct_initial_continuation(
    domain: ClusterSafetyDomain,
    *,
    enforce_legacy_reserve_gate: bool = True,
) -> tuple[tuple[TubeCommand, ...], str, ClusterContinuation]:
    """Select a certified terminal AND a reachable initial path as one pair.

    A safe terminal alone need not be reachable under the original recovery
    deadline and cluster import limit. Try the remaining declared candidates
    when a path fails; never change a limit or reset the initial state.
    """
    failures: list[str] = []
    initial_boxes = tuple(point_box(r.initial) for r in domain.regions)

    def certify(commands: tuple[TubeCommand, ...]) -> tuple[tuple[TubeCommand, ...], str, ClusterContinuation]:
        digest = certify_terminal(domain, commands)
        path = certify_continuation(domain, initial_boxes, 0, commands, digest,
                                    enforce_legacy_reserve_gate=enforce_legacy_reserve_gate)
        return commands, digest, path

    for fraction in (0.0, 0.25, 0.5, 0.75, 1.0):
        commands: list[TubeCommand] = []
        for r in domain.regions:
            p = [
                fraction * min(f.available_mw[i] for f in r.forecasts)
                if x.kind in ("wind", "pv")
                else 0.0
                for i, x in enumerate(r.devices.resources)
            ]
            q = [0.0] * len(p)
            demand = sum(
                sum((x.low + x.high) / 2 for x in f.load_q_mvar) for f in r.forecasts
            ) / len(r.forecasts) - sum(r.network.shunt_q_mvar)
            for i in sorted(
                range(len(p)),
                key=lambda i: 0 if r.devices.resources[i].kind == "svg" else 1,
            ):
                x = r.devices.resources[i]
                cap = sqrt(max(0.0, x.s_mva * x.s_mva - p[i] * p[i])) * 0.98
                if x.q_over_p is not None:
                    cap = min(cap, x.q_over_p * p[i] * 0.98)
                q[i] = min(x.q.high, cap, max(x.q.low, -cap, demand))
                demand -= q[i]
            commands.append(TubeCommand(p_mw=tuple(p), q_mvar=tuple(q)))
        try:
            return certify(tuple(commands))
        except ValueError as exc:
            failures.append(str(exc))
    # The initialized dispatch already reflects individual PCC limits. A common
    # renewable fraction can miss a feasible stationary point across members.
    standby = tuple(TubeCommand(
        p_mw=tuple(0.0 if resource.kind == "storage" else p
                   for resource, p in zip(r.devices.resources, r.initial.p_mw, strict=True)),
        q_mvar=r.initial.q_mvar,
    ) for r in domain.regions)
    try:
        return certify(standby)
    except ValueError as exc:
        failures.append(str(exc))
    raise ValueError(
        "joint initial continuation construction unproven: " + "; ".join(dict.fromkeys(failures))
    )


def settled(
    domain: ClusterSafetyDomain,
    boxes: tuple[DeviceBox, ...],
    commands: tuple[TubeCommand, ...],
) -> bool:
    terminals = terminal_boxes(domain, commands)
    def contains_energy(actual: DeviceBox, terminal: DeviceBox) -> bool:
        if isinstance(actual, MultiDeviceBox) and isinstance(terminal, MultiDeviceBox):
            return actual.storage_energy_mwh.keys() == terminal.storage_energy_mwh.keys() and all(
                terminal.storage_energy_mwh[key].low <= value.low <= value.high <= terminal.storage_energy_mwh[key].high
                for key, value in actual.storage_energy_mwh.items()
            )
        return (
            isinstance(actual, TubeBox) and isinstance(terminal, TubeBox)
            and terminal.energy_mwh.low <= actual.energy_mwh.low
            and actual.energy_mwh.high <= terminal.energy_mwh.high
        )

    return all(
        all(
            x.low == x.high == v
            for x, v in zip((*b.p_mw, *b.q_mvar), (*u.p_mw, *u.q_mvar), strict=True)
        )
        and contains_energy(b, terminal)
        for b, u, terminal in zip(boxes, commands, terminals, strict=True)
    )


def stopping_energy(region: ClusterRegionDomain, power: float) -> float:
    """Candidate-only estimate of energy during bounded PCS braking.

    This does not certify a path. It prevents the return heuristic from charging
    up to its energy target and only then noticing that the lagged PCS needs
    several more minutes to stop. Every chosen step and deadline is still proved.
    """
    model = region.devices
    if not isinstance(model, TubeDeviceModel):
        raise ValueError("legacy stopping estimate requires one declared PCS")
    storage = next(x for x in model.resources if x.kind == "storage")
    energy = 0.0
    for _ in range(120):
        if abs(power) < 1e-12:
            break
        alpha = storage.alpha_p
        radius = 0.98 * storage.ramp_p_mw / alpha
        command = max(
            storage.p.low,
            power - radius,
            min(storage.p.high, power + radius, -(1 - alpha) * power / alpha),
        )
        after = (1 - alpha) * power + alpha * command
        average = (power + after) / 2
        energy -= (
            average / model.eta_discharge if average >= 0 else average * model.eta_charge
        ) / 60
        power = after
    return energy


def _return_active_target(
    domain: ClusterSafetyDomain,
    index: int,
    box: DeviceBox,
    terminal: TubeCommand,
    minute: int,
) -> tuple[float, ...]:
    region = domain.regions[index]
    model = region.devices
    state = midpoint_state(box)
    target = list(terminal.p_mw)
    if isinstance(model, MultiDeviceModel):
        for i, resource in enumerate(model.resources):
            if resource.kind == "storage" and abs(state.p_mw[i]) > 1e-10:
                target[i] = -(1 - resource.alpha_p) * state.p_mw[i] / resource.alpha_p
        return tuple(target)

    if not isinstance(box, TubeBox):
        raise ValueError("the return state differs from the declared PCS model")
    i = next(i for i, item in enumerate(model.resources) if item.kind == "storage")
    storage = model.resources[i]
    band = energy_band(domain, index)
    deficit = band.low - box.energy_mwh.low
    excess = box.energy_mwh.high - band.high
    current_power = state.p_mw[i]
    braking = stopping_energy(region, current_power)
    can_brake = (
        box.energy_mwh.low + braking >= band.low
        and box.energy_mwh.high + braking <= band.high
    )
    remaining = max(1, region.recovery_deadline_minute - minute - 4)
    if can_brake and abs(current_power) > 1e-10:
        target[i] = -(1 - storage.alpha_p) * current_power / storage.alpha_p
    elif deficit > 0:
        target[i] = -min(
            -storage.p.low,
            1.3 * (deficit + 0.002) * 60 / (remaining * model.eta_charge),
        )
    elif excess > 0:
        target[i] = min(
            storage.p.high,
            1.3 * (excess + 0.002) * 60 * model.eta_discharge / remaining,
        )
    elif abs(current_power) > 1e-10:
        # Cancel the lagged midpoint. The following zero command settles the PCS.
        target[i] = -(1 - storage.alpha_p) * current_power / storage.alpha_p
    return tuple(target)


def certify_continuation(
    domain: ClusterSafetyDomain,
    initial: tuple[DeviceBox, ...],
    start: int,
    terminal: tuple[TubeCommand, ...],
    terminal_digest: str,
    proposal: tuple[TubeCommand, ...] | None = None,
    *,
    enforce_legacy_reserve_gate: bool = True,
) -> ClusterContinuation:
    commands, steps, boxes = construct_continuation_steps(
        domain,
        initial,
        start,
        terminal,
        proposal=proposal,
        checker=certify_step if enforce_legacy_reserve_gate else certify_physical_step,
    )
    return ClusterContinuation(
        context_id=domain.context_id,
        start_minute=start,
        initial=initial,
        commands=commands,
        steps=steps,
        terminal=boxes,
        terminal_commands=terminal,
        terminal_proof_digest=terminal_digest,
    )


class ContinuationStep(Protocol):
    @property
    def endpoints(self) -> tuple[DeviceBox, ...]: ...


StepT = TypeVar("StepT", bound=ContinuationStep)


def construct_continuation_steps(
    domain: ClusterSafetyDomain,
    initial: tuple[DeviceBox, ...],
    start: int,
    terminal: tuple[TubeCommand, ...],
    *,
    checker: Callable[
        [ClusterSafetyDomain, tuple[DeviceBox, ...], tuple[TubeCommand, ...], int], StepT
    ],
    proposal: tuple[TubeCommand, ...] | None = None,
) -> tuple[tuple[tuple[TubeCommand, ...], ...], tuple[StepT, ...], tuple[DeviceBox, ...]]:
    """Shared return search with an explicit verifier; grants no implicit safety label."""
    boxes = initial
    commands: list[tuple[TubeCommand, ...]] = []
    steps: list[StepT] = []
    for offset in range(domain.policy.maximum_return_minutes + 1):
        if (offset or proposal is None) and settled(domain, boxes, terminal):
            return tuple(commands), tuple(steps), boxes
        if offset == domain.policy.maximum_return_minutes:
            break
        minute = start + offset
        failure = "no certified return movement"
        for fraction in (
            (1.0,) if offset == 0 and proposal is not None else (1.0, 0.5, 0.25, 0.125, 0.0625)
        ):
            choices: list[TubeCommand] = []
            for i, (r, b, u) in enumerate(zip(domain.regions, boxes, terminal, strict=True)):
                if offset == 0 and proposal is not None:
                    choice = proposal[i]
                else:
                    state = midpoint_state(b)
                    p = _return_active_target(domain, i, b, u, minute)
                    target = TubeCommand(p_mw=p, q_mvar=u.q_mvar)
                    choice = approach_device_command(
                        model_at(r, minute),
                        state,
                        target,
                        movement_fraction=fraction,
                        next_model=model_at(r, minute + 1),
                    )
                    # The continuous certificate encloses P and Q in a box.
                    # A command on the wind Q/P cone can be valid at both
                    # endpoints yet fail that box while P is still rising.
                    # Stage Q behind the already attained active power.
                    q = list(choice.q_mvar)
                    for j, resource in enumerate(r.devices.resources):
                        if resource.q_over_p is not None:
                            cap = (
                                0.98
                                * resource.q_over_p
                                * max(0.0, min(b.p_mw[j].low, choice.p_mw[j]))
                            )
                            q[j] = min(cap, max(-cap, q[j]))
                    choice = choice.model_copy(update={"q_mvar": tuple(q)})
                choices.append(choice)
            try:
                step = checker(domain, boxes, tuple(choices), minute)
            except ValueError as exc:
                failure = str(exc)
            else:
                break
        else:
            raise ValueError(failure)
        commands.append(tuple(choices))
        steps.append(step)
        boxes = step.endpoints
    raise ValueError("return did not reach its certified invariant set within the search budget")
