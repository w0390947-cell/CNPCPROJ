"""Generate and certify the fleet cluster's time-indexed backup at startup."""

from dataclasses import replace

from oilfield_energy.modules.dispatch.contracts import ClusterIntervalObjective, IntervalStorage
from oilfield_energy.modules.dispatch.scip import solve_distributed_cluster_intervals
from oilfield_energy.modules.power_flow.contracts import PowerFactorEnvelopeFailure
from oilfield_energy.modules.resources.api import midpoint_state, point_box
from oilfield_energy.modules.resources.contracts import DeviceBox, MultiDeviceBox, TubeCommand
from oilfield_energy.workflows.cluster_execution.api import (
    NetworkCertificateCache,
    certify_cluster_finite_step,
    cluster_finite_continuation,
    prefer_loss_schedule,
    project_cluster_endpoints,
    project_cluster_energy_checkpoint,
    require_parent_import_capacity,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterContinuation,
    ClusterSafetyDomain,
    JointPathCertificate,
)

from .cluster_fleet import coordinate_fleet_window
from .single_interval import IntervalNumericalPorts


def _planning_ports(
    ports: tuple[IntervalNumericalPorts, ...], *, headroom: float,
) -> tuple[IntervalNumericalPorts, ...]:
    """Prefer preserving charge and room for device movement in backup proposals."""
    return tuple(replace(port, inputs=replace(
        port.inputs,
        min_voltage_pu=port.inputs.min_voltage_pu + 0.003 * headroom,
        max_voltage_pu=port.inputs.max_voltage_pu - 0.003 * headroom,
        branches=tuple(replace(branch, s_max_mva=branch.s_max_mva * (1 - 0.02 * headroom))
                       for branch in port.inputs.branches),
        min_power_factor=min(1, port.inputs.min_power_factor + 0.035 * headroom),
        pcc_min_mw=port.inputs.pcc_min_mw + (
            headroom * min(1.0, 0.1 * (port.inputs.pcc_max_mw - port.inputs.pcc_min_mw))
        ),
        # Do not consume finite energy merely to reduce purchases on a backup.
        storage_throughput_price=max(port.inputs.storage_throughput_price, 2 * max(port.inputs.purchase_price)),
    )) for port in ports)


def _inventory_matched_ports(
    ports: tuple[IntervalNumericalPorts, ...],
    retained: ClusterContinuation,
    targets: dict[int, dict[str, dict[str, tuple[float, float]]]],
) -> tuple[IntervalNumericalPorts, ...]:
    """Match the first backup's uncommitted inventory for loss comparisons only."""
    horizon = len(retained.commands)
    result: list[IntervalNumericalPorts] = []
    for port, box in zip(ports, retained.terminal, strict=True):
        if not isinstance(box, MultiDeviceBox):
            raise ValueError("loss comparison requires individual storage inventories")
        inputs = port.inputs
        storage: list[IntervalStorage] = []
        for device in inputs.storage:
            if (
                device.terminal_bounds(inputs.terminal_energy_tolerance_mwh) is None
                and device.id not in targets.get(horizon, {}).get(port.region, {})
            ):
                band = box.storage_energy_mwh[device.id]
                device = replace(device, terminal_mwh=(band.low + band.high) / 2)
                bounds = device.terminal_bounds(inputs.terminal_energy_tolerance_mwh)
                assert bounds is not None
                targets.setdefault(horizon, {}).setdefault(port.region, {})[device.id] = bounds
            storage.append(device)
        result.append(replace(port, inputs=replace(inputs, storage=tuple(storage))))
    return tuple(result)


def _correct_reactive(
    domain: ClusterSafetyDomain, aims: tuple[TubeCommand, ...], error: PowerFactorEnvelopeFailure,
) -> tuple[TubeCommand, ...]:
    residual = (error.q.low + error.q.high) / 2
    adjusted: list[TubeCommand] = []
    for region, aim in zip(domain.regions, aims, strict=True):
        q = list(aim.q_mvar)
        if error.region in (None, region.region):
            for i, device in enumerate(region.devices.resources):
                if device.kind == "svg":
                    previous = q[i]
                    q[i] = min(device.q.high, max(device.q.low, previous + residual))
                    residual -= q[i] - previous
        adjusted.append(aim.model_copy(update={"q_mvar": tuple(q)}))
    return tuple(adjusted)


def _move(
    domain: ClusterSafetyDomain, boxes: tuple[DeviceBox, ...], minute: int, targets: tuple[TubeCommand, ...],
    energy_bounds: dict[str, dict[str, tuple[float, float]]],
    network: NetworkCertificateCache,
) -> tuple[tuple[TubeCommand, ...], JointPathCertificate]:
    states = tuple(midpoint_state(box) for box in boxes)
    failure = ""
    for active, reactive in (
        (1.0, 1.0), (0.5, 0.5), (0.25, 0.25), (0.125, 0.125),
        (1.0, 0.0), (0.0, 1.0), (0.5, 0.0), (0.0, 0.5), (0.0, 0.0),
    ):
        aims = tuple(TubeCommand(
            p_mw=tuple(p + active * (target - p) for p, target in zip(state.p_mw, end.p_mw, strict=True)),
            q_mvar=tuple(q + reactive * (target - q) for q, target in zip(state.q_mvar, end.q_mvar, strict=True)),
        ) for state, end in zip(states, targets, strict=True))
        for attempt in range(2):
            commands = project_cluster_endpoints(domain, states, minute, aims)
            try:
                if energy_bounds:
                    commands = project_cluster_energy_checkpoint(domain, minute, states, commands, energy_bounds)
                step = certify_cluster_finite_step(domain, boxes, commands, minute, network_verifier=network)
                if minute + 1 < len(domain.regions[0].forecasts):
                    network(domain, step.endpoints, minute + 1)
                return commands, step
            except PowerFactorEnvelopeFailure as rejected:
                failure = str(rejected)
                corrected = _correct_reactive(domain, aims, rejected)
                if attempt or corrected == aims:
                    break
                aims = corrected
            except ValueError as rejected:
                failure = str(rejected)
                break
    raise ValueError(f"finite backup transition unproven at minute {minute}: {failure}")


def _segment(
    domain: ClusterSafetyDomain, ports: tuple[IntervalNumericalPorts, ...], opening: tuple[DeviceBox, ...],
    first: int, stop: int, solver_seconds: float, targets: dict[int, dict[str, dict[str, tuple[float, float]]]],
    *, regional_objective: ClusterIntervalObjective | None = None,
) -> tuple[list[tuple[TubeCommand, ...]], list[JointPathCertificate]]:
    interval = ports[0].inputs.step_minutes
    start = first * interval
    plans = coordinate_fleet_window(
        domain, ports, tuple(midpoint_state(box) for box in opening), start, solver_seconds, stop_period=stop,
        objective=regional_objective,
        solver=solve_distributed_cluster_intervals if regional_objective is not None else None,
    )
    boxes = opening
    network = NetworkCertificateCache(domain)
    commands: list[tuple[TubeCommand, ...]] = []
    steps: list[JointPathCertificate] = []
    for i in range(stop - first):
        aims = tuple(TubeCommand(
            p_mw=tuple(plan.resource_p_mw[x.resource_id][i] for x in region.devices.resources),
            q_mvar=tuple(plan.resource_q_mvar[x.resource_id][i] for x in region.devices.resources),
        ) for plan, region in zip(plans, domain.regions, strict=True))
        for offset in range(interval):
            minute = start + i * interval + offset
            command, proof = _move(domain, boxes, minute, aims, targets.get(minute + 1, {}), network)
            commands.append(command)
            steps.append(proof)
            boxes = proof.endpoints
    return commands, steps


def build_cluster_finite_backup(
    domain: ClusterSafetyDomain, ports: tuple[IntervalNumericalPorts, ...], solver_seconds: float,
    *, regional_objective: ClusterIntervalObjective | None = None,
) -> ClusterContinuation:
    for region in domain.regions:
        require_parent_import_capacity(region, 0, len(region.forecasts))
    initial = tuple(point_box(r.initial) for r in domain.regions)
    boxes = initial
    commands: list[tuple[TubeCommand, ...]] = []
    steps: list[JointPathCertificate] = []
    periods = len(ports[0].inputs.purchase_price)
    candidates = tuple(_planning_ports(ports, headroom=margin) for margin in (1.0, 0.5, 0.0))
    targets: dict[int, dict[str, dict[str, tuple[float, float]]]] = {}
    for row in domain.energy_targets:
        bounds = targets.setdefault(row.minute, {}).setdefault(row.region, {})
        low, high = bounds.get(row.device_id, (row.low_mwh, row.high_mwh))
        bounds[row.device_id] = max(low, row.low_mwh), min(high, row.high_mwh)
    first = 0
    while first < periods:
        failures: list[str] = []
        for width in (4, 2, 1):
            stop = min(periods, first + width)
            for planning_ports in candidates:
                try:
                    new_commands, new_steps = _segment(
                        domain, planning_ports, boxes, first, stop, solver_seconds, targets,
                    )
                except ValueError as rejected:
                    failures.append(str(rejected))
                else:
                    break
            else:
                continue
            break
        else:
            raise ValueError(f"finite backup unproven from interval {first}. " + " / ".join(dict.fromkeys(failures)))
        commands.extend(new_commands)
        steps.extend(new_steps)
        boxes = new_steps[-1].endpoints
        first = stop
    retained = cluster_finite_continuation(domain, 0, initial, tuple(commands), tuple(steps))
    if regional_objective is None or regional_objective.mode != "loss" or domain.device_command_events:
        return retained
    # Keep the complete proven fallback while assembling a second schedule.
    # A failure anywhere in the new trajectory discards the entire alternative.
    boxes = initial
    commands, steps = [], []
    try:
        comparable = _inventory_matched_ports(candidates[-1], retained, targets)
        for first in range(0, periods, 4):
            new_commands, new_steps = _segment(
                domain, comparable, boxes, first, min(periods, first + 4), solver_seconds, targets,
                regional_objective=regional_objective,
            )
            commands.extend(new_commands)
            steps.extend(new_steps)
            boxes = new_steps[-1].endpoints
        alternate = cluster_finite_continuation(domain, 0, initial, tuple(commands), tuple(steps))
        for port, box in zip(comparable, alternate.terminal, strict=True):
            if not isinstance(box, MultiDeviceBox):
                return retained
            for key, (low, high) in targets.get(len(commands), {}).get(port.region, {}).items():
                band = box.storage_energy_mwh[key]
                if not low <= band.low <= band.high <= high:
                    return retained
        return prefer_loss_schedule(domain, retained, alternate, regional_objective.voltage_budget_pu2)
    except (ValueError, FloatingPointError, OverflowError):
        return retained
