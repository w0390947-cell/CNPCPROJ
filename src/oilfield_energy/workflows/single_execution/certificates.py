"""Certify continued operation with invariant standby or a finite command schedule."""

from hashlib import sha256

from oilfield_energy.modules.control.api import (
    backup_command_candidates,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval
from oilfield_energy.modules.resources.api import (
    certify_device_transition,
    point_box,
    validate_device_box,
)
from oilfield_energy.modules.resources.contracts import (
    DeviceBox,
    DeviceState,
    MultiDeviceBox,
    MultiDeviceModel,
    TubeBox,
    TubeCommand,
)

from .contracts_unified import (
    SingleForecastEnvelope,
    UnifiedDomain,
    UnifiedPlanCertificate,
)
from .finite_backup import certified_command_prefix, certify_finite_plan
from .load_dynamics import path_forecast
from .network import (
    device_model_at as device_model_at,
)
from .network import (
    forecast_at as forecast_at,
)
from .network import (
    unified_network_box as unified_network_box,
)
from .tasks import TaskCertificateUnavailable, complete_energy_task


def _terminal(domain: UnifiedDomain, box: DeviceBox) -> bool:
    return all(
        x.low == x.high == u
        for x, u in zip(
            (*box.p_mw, *box.q_mvar),
            (*domain.terminal_command.p_mw, *domain.terminal_command.q_mvar),
            strict=True,
        )
    )


def find_invariant_standby(domain: UnifiedDomain, initial: DeviceState) -> UnifiedDomain | None:
    """Find a reachable constant command certified across the full forecast."""
    def reachable(candidate: UnifiedDomain) -> bool:
        try:
            certify_unified_terminal(candidate)
            # Terminal-task recovery is separately checked at admission. First establish
            # whether the initial state can reach this invariant command at all.
            safety = candidate.model_copy(update={"energy_task": None, "additional_energy_tasks": ()})
            certify_unified_plan(safety, point_box(initial), 0, require_task=False)
        except ValueError:
            return False
        return True

    if reachable(domain):
        return domain
    resources = domain.devices.resources
    firm = {r.resource_id: min(g.minimum_available_mw for f in domain.forecasts
                               for g in f.generation if g.resource_id == r.resource_id)
            for r in resources if r.kind in ("wind", "pv")}
    # Clip each affected device before trying fleet-wide reductions. A local
    # opening cap does not require shedding generation from the other devices.
    for resource_id, opening in domain.opening_renewable_availability.items():
        firm[resource_id] = min(firm[resource_id], opening.end_mw)
    standby = domain.terminal_command
    seen = {standby}
    for power in (initial.p_mw, standby.p_mw):
        for fraction in (1.0, 0.75, 0.5, 0.25, 0.0):
            active = tuple(min(firm[r.resource_id], p) * fraction if r.resource_id in firm else 0.0
                           for r, p in zip(resources, power, strict=True))
            for reactive in (initial.q_mvar, standby.q_mvar, tuple(min(r.q.high, max(0.0, r.q.low)) for r in resources)):
                command = TubeCommand(p_mw=active, q_mvar=reactive)
                if command in seen:
                    continue
                seen.add(command)
                candidate = domain.model_copy(update={"terminal_command": command})
                if reachable(candidate):
                    return candidate
    return None


def select_terminal_command(domain: UnifiedDomain, initial: DeviceState) -> UnifiedDomain:
    return find_invariant_standby(domain, initial) or domain


def certify_unified_terminal(domain: UnifiedDomain) -> str:
    command = domain.terminal_command
    if any(
        p != 0
        and (
            not isinstance(domain.devices, MultiDeviceModel)
            or resource.kind == "storage"
        )
        for resource, p in zip(domain.devices.resources, command.p_mw, strict=True)
    ):
        raise ValueError(
            "an invariant terminal policy requires zero PCS power and the declared generation model"
        )
    p = tuple(PowerInterval(low=value, high=value) for value in command.p_mw)
    q = tuple(PowerInterval(low=value, high=value) for value in command.q_mvar)
    if isinstance(domain.devices, MultiDeviceModel):
        box = MultiDeviceBox(
            p_mw=p,
            q_mvar=q,
            storage_energy_mwh={
                s.resource_id: s.energy_mwh for s in domain.devices.storages
            },
        )
    else:
        box = TubeBox(p_mw=p, q_mvar=q, energy_mwh=domain.devices.energy_mwh)
    digest = sha256()
    seen: set[str] = set()
    for k in range(len(domain.forecasts)):
        forecast = path_forecast(domain, k)
        identity = forecast.model_dump_json()
        if identity in seen:
            continue
        seen.add(identity)
        transition = certify_device_transition(device_model_at(domain, k), box, command)
        if transition.endpoint != box:
            raise ValueError("terminal device set is not invariant")
        network = unified_network_box(domain, box, forecast, reusable=True)
        if not network.certified:
            raise ValueError("terminal AC continuation unavailable: " + network.reason)
        digest.update(network.model_dump_json().encode())
    return digest.hexdigest()


def certify_unified_plan(
    domain: UnifiedDomain,
    initial: DeviceBox,
    start: int,
    proposal: tuple[TubeCommand, ...] = (),
    *,
    require_task: bool = True,
) -> UnifiedPlanCertificate:
    """Prefer PCS-independent recovery, retry the full scaled tail if needed."""
    if domain.finite_backup is not None:
        return certify_finite_plan(domain, initial, start, proposal)
    try:
        return _certify_plan(domain, initial, start, proposal, require_task, True)
    except ValueError as independent_error:
        try:
            return _certify_plan(domain, initial, start, proposal, require_task, False)
        except ValueError as scaled_error:
            # Preserve the hard-task failure classification used at startup.
            if isinstance(independent_error, TaskCertificateUnavailable):
                raise independent_error from scaled_error
            raise scaled_error from independent_error


def _certify_plan(
    domain: UnifiedDomain,
    initial: DeviceBox,
    start: int,
    proposal: tuple[TubeCommand, ...],
    require_task: bool,
    independent_pcs: bool,
) -> UnifiedPlanCertificate:
    box = initial
    commands: list[TubeCommand] = []
    digest = sha256()
    schedule = domain.command_energy_schedule
    if schedule is not None and start <= len(schedule.commands):
        for command, box, proof in certified_command_prefix(domain, initial, start, proposal):
            commands.append(command)
            digest.update(proof)
    for offset in range(len(commands), max(len(commands), len(proposal)) + domain.research.backup_maximum_steps + 1):
        if offset >= len(proposal) and _terminal(domain, box):
            plan = UnifiedPlanCertificate(
                start_step=start,
                initial=initial,
                commands=tuple(commands),
                terminal=box,
                network_proof_digest=digest.hexdigest(),
            )
            try:
                return complete_energy_task(domain, plan, certify_unified_plan)
            except TaskCertificateUnavailable as exc:
                if require_task:
                    raise
                return plan.model_copy(update={"task_reason": str(exc)})
        model = device_model_at(domain, start + offset)
        # Smaller certified backup movements recover paths whose independent
        # P/Q box would otherwise lose too much correlation. No failed trial
        # advances time, state, energy, or the retained certificate.
        fractions = (
            (1.0,) if offset < len(proposal) else (1.0, 0.5, 0.25, 0.125, 0.0625)
        )
        failure = "backup path unavailable"
        accepted = None
        for fraction in fractions:
            try:
                candidates = (
                    (proposal[offset],)
                    if offset < len(proposal)
                    else backup_command_candidates(
                        model,
                        box,
                        domain.terminal_command,
                        movement_fraction=fraction,
                        next_model=device_model_at(domain, start + offset + 1),
                        independent_pcs=independent_pcs,
                    )
                )
            except ValueError as exc:
                failure = str(exc)
                continue
            for command in candidates:
                try:
                    transition = certify_device_transition(model, box, command)
                    validate_device_box(
                        device_model_at(domain, start + offset + 1), transition.endpoint
                    )
                    network = unified_network_box(
                        domain,
                        transition.path,
                        path_forecast(domain, start + offset),
                        reusable=True,
                    )
                    if not network.certified:
                        raise ValueError(
                            "backup path AC certificate unavailable: " + network.reason
                        )
                except ValueError as exc:
                    failure = str(exc)
                else:
                    accepted = command, transition, network
                    break
            if accepted is not None:
                break
        if accepted is None:
            raise ValueError(failure)
        command, transition, network = accepted
        digest.update(network.model_dump_json().encode())
        commands.append(command)
        box = transition.endpoint
    raise ValueError(
        "backup does not enter its invariant terminal set within the declared horizon"
    )


class ObservationOutsideForecast(ValueError):
    """An observed input disproves a precondition of the retained certificate."""


def validate_unified_observation(
    domain: UnifiedDomain, step: int, actual: SingleForecastEnvelope
) -> None:
    expected = forecast_at(domain, step)
    loads = {x.bus: x for x in actual.loads}
    generation = {x.resource_id: x.minimum_available_mw for x in actual.generation}
    if len(loads) != len(actual.loads) or loads.keys() != {
        x.bus for x in expected.loads
    }:
        raise ValueError("load observation identities differ")
    for bound in expected.loads:
        value = loads[bound.bus]
        if value.p_mw.low != value.p_mw.high or value.q_mvar.low != value.q_mvar.high:
            raise ValueError("load observation must identify a measured point")
        if not bound.p_mw.contains(value.p_mw.low) or not bound.q_mvar.contains(value.q_mvar.low):
            raise ObservationOutsideForecast("load observation left the declared forecast envelope")
    if (
        len(generation) != len(actual.generation)
        or generation.keys() != {x.resource_id for x in expected.generation}
    ):
        raise ValueError("generation observation identities differ")
    if any(generation[x.resource_id] < x.minimum_available_mw for x in expected.generation):
        raise ObservationOutsideForecast("renewable availability left the declared forecast envelope")
