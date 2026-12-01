"""Shared economic-target projection; deliberately performs no task admission."""

# pyright: strict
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
