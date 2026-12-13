"""Shared economic-target projection; deliberately performs no task admission."""

# pyright: strict
from collections.abc import Iterator

from oilfield_energy.modules.control.api import adjust_energy_checkpoint, approach_device_command
from oilfield_energy.modules.resources.contracts import DeviceState, TubeCommand

from .contracts_safety import ClusterSafetyDomain
from .safety_network import model_at


def commands_for_endpoints(
    domain: ClusterSafetyDomain,
    states: tuple[DeviceState, ...],
    minute: int,
    targets: tuple[TubeCommand, ...],
) -> tuple[TubeCommand, ...]:
    """Invert lag and approach feasible commands, without calling a supervisor."""
    choices: list[TubeCommand] = []
    for r, s, t in zip(domain.regions, states, targets, strict=True):
        model = model_at(r, minute)
        p = tuple(
            old + (value - old) / x.alpha_p
            for old, value, x in zip(s.p_mw, t.p_mw, model.resources, strict=True)
        )
        q = [
            old + (value - old) / model.alpha_q
            for old, value in zip(s.q_mvar, t.q_mvar, strict=True)
        ]
        for i, x in enumerate(model.resources):
            if x.q_over_p is not None:
                cap = 0.98 * x.q_over_p * max(0.0, min(s.p_mw[i], p[i]))
                q[i] = max(-cap, min(cap, q[i]))
        choices.append(
            approach_device_command(
                model,
                s,
                TubeCommand(p_mw=p, q_mvar=tuple(q)),
                next_model=model_at(r, minute + 1),
            )
        )
    return tuple(choices)


def terminal_energy_commands(
    domain: ClusterSafetyDomain, minute: int, states: tuple[DeviceState, ...],
    commands: tuple[TubeCommand, ...], bounds: dict[str, dict[str, tuple[float, float]]],
) -> tuple[TubeCommand, ...]:
    """Correct a pending terminal miss from the last measured state before joint admission."""
    return tuple(
        adjust_energy_checkpoint(model_at(region, minute), model_at(region, minute + 1), state, command,
                                 bounds[region.region]) if region.region in bounds else command
        for region, state, command in zip(domain.regions, states, commands, strict=True)
    )


def scaled_economic_commands(
    domain: ClusterSafetyDomain, retained: tuple[TubeCommand, ...], target: tuple[TubeCommand, ...],
) -> Iterator[tuple[tuple[TubeCommand, ...], str]]:
    """Approach a plan from the retained command while keeping its storage energy schedule."""
    seen = {retained, target}
    for fraction, reactive_only in ((0.5, False), (0.25, False), (0.25, True), (0.125, True), (0.0625, True)):
        commands = tuple(
            TubeCommand(
                p_mw=tuple(
                    old if reactive_only or resource.kind == "storage" else old + fraction * (new - old)
                    for resource, old, new in zip(region.devices.resources, base.p_mw, goal.p_mw, strict=True)
                ),
                q_mvar=tuple(
                    old + fraction * (new - old) for old, new in zip(base.q_mvar, goal.q_mvar, strict=True)
                ),
            )
            for region, base, goal in zip(domain.regions, retained, target, strict=True)
        )
        if commands not in seen:
            seen.add(commands)
            channel = "仅调整无功" if reactive_only else "调整非储能有功及无功"
            yield commands, f"按计划与认证备用之间的 {fraction:.1%} 差额{channel}，保留备用储能有功。"
