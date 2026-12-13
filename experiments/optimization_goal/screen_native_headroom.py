"""Bound potential savings from the native billing samples and branch physics."""

import argparse
import json
from dataclasses import asdict, dataclass
from fractions import Fraction
from hashlib import sha256
from math import fsum, inf, nextafter
from pathlib import Path
from typing import TypedDict

import numpy as np
from numpy.typing import NDArray

from oilfield_energy.bootstrap.adapters.local_operation import prepare_local_region
from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.kernel.enclosures import lower
from oilfield_energy.modules.power_flow.contracts import RadialEnvelope
from oilfield_energy.modules.resources.api import (
    active_settling_resolution,
    device_response,
    sample_device_path,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
)
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.research_case.api import (
    RegionalOperation,
    profile_energy_events,
)
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile
from oilfield_energy.workflows.research_case.contracts_hour import FrozenFleetRun
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.api import device_model_at, renewable_braking_models
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain
from tools.screen_yanan_economic_headroom import (
    SlotStorageSchedule,
    solve_slot_relaxation,
)

from .causal_availability import held_availability_limits


class StorageRelaxationOptions(TypedDict):
    sample_seconds: int
    terminal_mwh: dict[str, float]
    relax_storage_sampling: bool
    slot_minutes: int


@dataclass(frozen=True)
class StorageCandidateReserve:
    energy_mwh: float
    power_fraction: float
    movement_purchase_allowance_mwh: float | None = None
    slot_minutes: int | None = None
    account_for_renewable_response: bool = False


def planning_renewable_path_mw(
    domain: UnifiedDomain,
    opening: MultiDeviceState,
    renewable: tuple[int, ...],
    sample_seconds: int,
) -> NDArray[np.float64]:
    """Estimate per-minute usable renewable MW for the storage candidate LP."""
    if sample_seconds <= 0 or 60 % sample_seconds:
        raise ValueError("planning samples must divide a minute")
    next_models = renewable_braking_models(domain)
    values = np.zeros((len(next_models), len(domain.devices.resources)), dtype=np.float64)
    power = list(opening.p_mw)
    end_weight = Fraction(60 - sample_seconds, 120)
    for minute, following in enumerate(next_models):
        model = device_model_at(domain, minute)
        for i in renewable:
            resource = model.resources[i]
            start = Fraction(power[i])
            response = device_response(
                start,
                resource.p.high,
                resource.alpha_p,
                active_settling_resolution(model, resource),
            )
            end = min(
                response,
                start + Fraction(resource.ramp_p_mw),
                Fraction(following.resources[i].p.high),
                Fraction(resource.p.high),
            )
            if resource.endpoint_p_max_mw is not None:
                end = min(end, Fraction(resource.endpoint_p_max_mw))
            values[minute, i] = float((1 - end_weight) * start + end_weight * end)
            power[i] = float(end)
    return values


def native_purchase_floor(
    network: RadialEnvelope,
    net_bus_lower_mw: NDArray[np.float64],
    roots: tuple[int, ...],
    *,
    include_losses: bool,
) -> NDArray[np.float64]:
    """Return root sending MW floors by sample and branch under nonnegative imports."""
    downstream = net_bus_lower_mw.copy()
    root_position = {branch: i for i, branch in enumerate(roots)}
    floor = np.zeros((len(net_bus_lower_mw), len(roots)))
    denominator = Fraction(network.base_mva) * Fraction(network.voltage_max_pu) ** 2
    for index in reversed(range(len(network.branches))):
        line = network.branches[index]
        receiving = downstream[:, line.child]
        sending = receiving
        if include_losses and line.r_pu > 0:
            positive = np.maximum(receiving, 0)
            square = np.maximum(0, np.nextafter(positive * positive, -inf))
            coefficient = lower(Fraction(line.r_pu) / denominator)
            losses = np.maximum(0, np.nextafter(coefficient * square, -inf))
            sending = np.nextafter(receiving + losses, -inf)
        if index in root_position:
            floor[:, root_position[index]] = np.maximum(0, sending)
        downstream[:, line.parent] = np.nextafter(downstream[:, line.parent] + sending, -inf)
    return floor


def fixed_storage_bounds(
    operation: RegionalOperation,
    branch_ids: tuple[str, ...],
    plan_path: Path,
    baseline_result_sha256: str,
    baseline_input_sha256: str,
    state_context: Path,
    terminal_mwh: dict[str, float],
    candidate_reserve: StorageCandidateReserve | None,
    *,
    causal_renewable_observations: bool = False,
) -> dict[str, object]:
    """Bound purchases with the archived active PCS trajectory and each feeder balanced."""
    raw = plan_path.read_bytes()
    plan = json.loads(raw)
    context_raw = state_context.read_bytes()
    context = json.loads(context_raw)
    domain = UnifiedDomain.model_validate(plan["domain"])
    initial = MultiDeviceState.model_validate(plan["initial"])
    devices = domain.devices
    backup = domain.finite_backup
    if (
        context["archive_run_sha256"] != baseline_result_sha256
        or context["frozen_archive_sha256"] != baseline_input_sha256
        or context["initial_storage_mwh"] != initial.storage_energy_mwh
        or domain.network != operation.network
        or not isinstance(devices, MultiDeviceModel)
        or tuple(r.resource_id for r in devices.resources)
        != tuple(r.resource_id for r in operation.devices)
        or backup is None
        or len(backup.commands) != operation.study.periods * operation.study.step_minutes
    ):
        raise ValueError("fixed storage bound requires the matched original case and complete plan")
    network = domain.network
    roots = tuple(i for i, branch in enumerate(network.branches) if branch.parent == network.slack)
    declared = {
        (line.flow_branch_id, line.station_bus) for line in operation.study.daily_power_factor_lines
    }
    if (
        not roots
        or network.slack in operation.coordinates
        or any(
            (branch_ids[i], network.buses[network.branches[i].child]) not in declared for i in roots
        )
    ):
        raise ValueError("incomer bound requires each root line and a resource-free slack")
    storage = tuple(i for i, resource in enumerate(devices.resources) if resource.kind == "storage")
    renewable = tuple(
        i for i, resource in enumerate(devices.resources) if resource.kind in ("wind", "pv")
    )
    for i in storage:
        key = devices.resources[i].resource_id
        if (
            initial.p_mw[i] != context["initial_execution_p_mw"][key]
            or initial.q_mvar[i] != context["initial_execution_q_mvar"][key]
        ):
            raise ValueError("fixed storage opening P/Q differs from the archived boundary")
    model = devices.model_copy(update={"resources": tuple(devices.resources[i] for i in storage)})
    state = MultiDeviceState(
        p_mw=tuple(initial.p_mw[i] for i in storage),
        q_mvar=tuple(initial.q_mvar[i] for i in storage),
        storage_energy_mwh=initial.storage_energy_mwh,
    )
    totals: dict[str, list[list[float]]] = {
        key: [[] for _ in roots]
        for key in (
            "native_lossless",
            "native_including_losses",
            "firm_including_losses",
        )
    }
    causal_mwh: dict[str, list[float]] = {}
    if causal_renewable_observations:
        if operation.events or operation.study.curve_interpolation != "hold":
            raise ValueError(
                "causal availability screening requires a held baseline without events"
            )
        for label in ("held_firm", "opening_observed", "knot_observed"):
            totals[label] = [[] for _ in roots]
            causal_mwh[label] = []
    clock = operation.plant.start
    start_second = clock.hour * 3600 + clock.minute * 60 + clock.second
    published = operation.availability
    sample_seconds = operation.sampling.step_seconds
    bus_load_mw: list[NDArray[np.float64]] = []
    firm_available_mw: list[NDArray[np.float64]] = []
    for minute, command in enumerate(backup.commands):
        external = operation.external(minute)
        trace = sample_device_path(
            model,
            state,
            TubeCommand(
                p_mw=tuple(command.p_mw[i] for i in storage),
                q_mvar=tuple(command.q_mvar[i] for i in storage),
            ),
            step_seconds=sample_seconds,
        )
        state = trace.samples[-1].state
        if not isinstance(state, MultiDeviceState):
            raise ValueError("fixed storage trace lost the identified inventory")
        samples = external.samples[:-1]
        load = np.asarray([sample.load_p_mw for sample in samples])
        if np.any(load[:, network.slack]):
            raise ValueError("incomer bound requires a slack without direct load")
        availability = np.asarray([sample.available_mw for sample in samples])
        bus_load_mw.append(load.mean(axis=0))
        storage_p = np.asarray([sample.state.p_mw for sample in trace.samples[:-1]])
        for column, i in enumerate(storage):
            bus = operation.coordinates[i]
            load[:, bus] = np.nextafter(load[:, bus] - storage_p[:, column], -inf)
        native, firm = load.copy(), load.copy()
        causal_net = {label: load.copy() for label in causal_mwh}
        causal_generation = dict.fromkeys(causal_mwh, 0.0)
        bounded = device_model_at(domain, minute)
        for i in renewable:
            bus = operation.coordinates[i]
            available = availability[:, i]
            native[:, bus] = np.nextafter(native[:, bus] - available, -inf)
            if causal_renewable_observations:
                baseline = published[devices.resources[i].resource_id][
                    minute // operation.study.step_minutes
                ]
                limits = held_availability_limits(
                    available,
                    baseline,
                    devices.resources[i].p.high,
                    start_second + minute * 60,
                    operation.sampling,
                )
                for label, limit in zip(causal_mwh, limits, strict=True):
                    causal_net[label][:, bus] = np.nextafter(
                        causal_net[label][:, bus] - limit, -inf
                    )
                    causal_generation[label] += (
                        (
                            float(limit.sum())
                            if isinstance(limit, np.ndarray)
                            else limit * len(samples)
                        )
                        * sample_seconds
                        / 3600
                    )
            accepted = np.minimum(available, bounded.resources[i].p.high)
            firm[:, bus] = np.nextafter(firm[:, bus] - accepted, -inf)
            availability[:, i] = accepted
        firm_available_mw.append(availability.mean(axis=0))
        for key, net, losses in (
            ("native_lossless", native, False),
            ("native_including_losses", native, True),
            ("firm_including_losses", firm, True),
            *((label, values, True) for label, values in causal_net.items()),
        ):
            floor = native_purchase_floor(network, net, roots, include_losses=losses)
            for bucket, values in zip(totals[key], floor.T, strict=True):
                bucket.append(nextafter(fsum(values), -inf))
        for label, value in causal_generation.items():
            causal_mwh[label].append(value)
    step_minutes = operation.study.step_minutes
    bounds = {
        key: {
            branch_ids[index]: lower(
                sum((Fraction(value) for value in bucket), Fraction(0)) * sample_seconds / 3600
            )
            for index, bucket in zip(roots, buckets, strict=True)
        }
        for key, buckets in totals.items()
    }
    slot_bounds = [
        {
            key: {
                branch_ids[index]: lower(
                    sum(
                        (
                            Fraction(value)
                            for value in bucket[slot_start : slot_start + step_minutes]
                        ),
                        Fraction(0),
                    )
                    * sample_seconds
                    / 3600
                )
                for index, bucket in zip(roots, buckets, strict=True)
            }
            for key, buckets in totals.items()
        }
        for slot_start in range(0, len(backup.commands), step_minutes)
    ]
    study = operation.study
    study = study.model_copy(
        update={
            "storage": tuple(
                storage.model_copy(update={"initial_mwh": initial.storage_energy_mwh[storage.id]})
                for storage in study.storage
            )
        }
    )
    slot_minutes: int = study.step_minutes
    if candidate_reserve is not None and candidate_reserve.slot_minutes is not None:
        slot_minutes = candidate_reserve.slot_minutes
    if slot_minutes <= 0 or study.step_minutes % slot_minutes:
        raise ValueError("storage candidate slots must divide the frozen profile interval")
    slots = study.periods * (study.step_minutes // slot_minutes)
    bus_slots = np.asarray(bus_load_mw).reshape(slots, slot_minutes, -1).mean(axis=1)
    firm_slots = np.asarray(firm_available_mw).reshape(slots, slot_minutes, -1).mean(axis=1)
    response_slots: NDArray[np.float64] | None = None
    if candidate_reserve is not None and candidate_reserve.account_for_renewable_response:
        response_minutes = planning_renewable_path_mw(domain, initial, renewable, sample_seconds)
        response_slots = (
            np.minimum(np.asarray(firm_available_mw), response_minutes)
            .reshape(slots, slot_minutes, -1)
            .mean(axis=1)
        )
    storage_schedules: dict[str, SlotStorageSchedule] = {}
    amounts = separate_incomer_bounds(
        operation,
        study,
        branch_ids,
        bus_slots,
        firm_slots,
        minimum_branch_losses_mw(operation, bus_slots, firm_slots),
        sample_seconds=sample_seconds,
        terminal_mwh=terminal_mwh,
        storage_schedules=storage_schedules,
        candidate_reserve=candidate_reserve,
        slot_minutes=slot_minutes,
        candidate_availability_mw=response_slots,
    )
    return {
        "plan_sha256": sha256(raw).hexdigest(),
        "context_sha256": sha256(context_raw).hexdigest(),
        "terminal_mwh": state.storage_energy_mwh,
        "purchase_lower_mwh_by_incomer": bounds,
        "slot_purchase_lower_mwh_by_incomer": slot_bounds,
        "purchase_lower_mwh": {
            key: lower(sum((Fraction(value) for value in rows.values()), Fraction(0)))
            for key, rows in bounds.items()
        },
        **(
            {
                "causal_renewable_available_mwh": {
                    label: fsum(rows) for label, rows in causal_mwh.items()
                }
            }
            if causal_mwh
            else {}
        ),
        "firm_flexible_storage": {
            "relaxed_storage_slot_minutes": slot_minutes,
            "candidate_renewable_availability": (
                "actuator_planning_path" if response_slots is not None else "firm_interval_capacity"
            ),
            "purchase_lower_mwh_by_incomer": {
                key: row["purchase_mwh"] for key, row in amounts.items()
            },
            "purchase_lower_mwh": lower(
                sum(
                    (Fraction(row["purchase_mwh"]) for row in amounts.values()),
                    Fraction(0),
                )
            ),
            "relaxed_storage_schedule": {
                key: asdict(schedule) for key, schedule in storage_schedules.items()
            },
            **(
                {
                    "reserved_candidate_purchase_mwh": fsum(
                        row["reserved_storage_purchase_mwh"] for row in amounts.values()
                    ),
                    "movement_purchase_allowance_mwh_per_incomer": (
                        candidate_reserve.movement_purchase_allowance_mwh
                    ),
                }
                if candidate_reserve is not None
                else {}
            ),
        },
    }


def minimum_branch_losses_mw(
    operation: RegionalOperation,
    mean_load_mw: np.ndarray,
    mean_available_mw: np.ndarray,
) -> np.ndarray:
    """Bound resistive losses from required downstream active power and maximum voltage."""
    net_demand = mean_load_mw.copy()
    network = operation.network
    for device, bus, available in zip(
        operation.devices,
        operation.coordinates,
        mean_available_mw.T,
        strict=True,
    ):
        if device.kind != "svg":
            net_demand[:, bus] -= available
    losses = np.zeros((len(net_demand), len(network.branches)))
    for index in range(len(network.branches) - 1, -1, -1):
        branch = network.branches[index]
        downstream = net_demand[:, branch.child]
        # A positive net demand must pass through the receiving terminal.
        # Jensen's inequality bounds mean squared current from mean real power.
        positive = np.maximum(0, downstream - 1e-9)
        losses[:, index] = (
            branch.r_pu * positive**2 / (network.base_mva * network.voltage_max_pu**2)
        )
        net_demand[:, branch.parent] += downstream
    return losses


def separate_incomer_bounds(
    operation: RegionalOperation,
    study: SingleFleetProfile,
    branch_ids: tuple[str, ...],
    bus_load_mw: np.ndarray,
    device_availability_mw: np.ndarray,
    branch_loss_mw: np.ndarray,
    terminal_mwh: dict[str, float],
    sample_seconds: int,
    storage_schedules: dict[str, SlotStorageSchedule],
    candidate_reserve: StorageCandidateReserve | None = None,
    *,
    slot_minutes: int | None = None,
    candidate_availability_mw: NDArray[np.float64] | None = None,
) -> dict[str, dict[str, float]]:
    """Relax each subtree separately when every root incomer must receive power."""
    network = operation.network
    minutes = study.step_minutes if slot_minutes is None else slot_minutes
    if network.slack in operation.coordinates or np.any(bus_load_mw[:, network.slack]):
        raise ValueError("separate incomer bound requires a resource-free slack with zero demand")
    roots = tuple(i for i, branch in enumerate(network.branches) if branch.parent == network.slack)
    declared = {(line.flow_branch_id, line.station_bus) for line in study.daily_power_factor_lines}
    if not roots or any(
        (branch_ids[i], network.buses[network.branches[i].child]) not in declared for i in roots
    ):
        raise ValueError("every root incomer must have a declared receiving terminal")
    root_by_bus: dict[int, int] = {}
    for index, branch in enumerate(network.branches):
        root_by_bus[branch.child] = (
            index if branch.parent == network.slack else root_by_bus[branch.parent]
        )

    bounds: dict[str, dict[str, float]] = {}
    for root in roots:
        buses = [bus for bus, owner in root_by_bus.items() if owner == root]
        lines = [i for i, b in enumerate(network.branches) if root_by_bus[b.child] == root]
        devices = tuple(
            (i, device)
            for i, (device, bus) in enumerate(
                zip(operation.devices, operation.coordinates, strict=True)
            )
            if root_by_bus[bus] == root
        )
        renewables = [i for i, device in devices if device.kind in ("wind", "pv")]
        storage_ids = {device.resource_id for _, device in devices if device.kind == "storage"}
        local = study.model_copy(
            update={"storage": tuple(d for d in study.storage if d.id in storage_ids)}
        )
        floor = np.maximum(0, branch_loss_mw[:, lines].sum(axis=1) - 1e-9)
        demand = bus_load_mw[:, buses].sum(axis=1) + floor
        available = device_availability_mw[:, renewables].sum(axis=1)
        options: StorageRelaxationOptions = {
            "sample_seconds": sample_seconds,
            "terminal_mwh": {key: terminal_mwh[key] for key in storage_ids},
            "relax_storage_sampling": True,
            "slot_minutes": minutes,
        }
        bounds[branch_ids[root]] = {
            "purchase_mwh": solve_slot_relaxation(
                local,
                demand,
                available,
                minimize_cost=False,
                record_storage=storage_schedules.update if candidate_reserve is None else None,
                **options,
            ),
            "cost_cny": solve_slot_relaxation(
                local, demand, available, minimize_cost=True, **options
            ),
            "idle_storage_purchase_mwh": solve_slot_relaxation(
                local.model_copy(update={"storage": ()}),
                demand,
                available,
                sample_seconds=sample_seconds,
                terminal_mwh={},
                minimize_cost=False,
                relax_storage_sampling=False,
                slot_minutes=minutes,
            ),
        }
        if candidate_reserve is not None:
            reserve = candidate_reserve.energy_mwh
            if any(
                not d.minimum_mwh + reserve <= min(d.initial_mwh, terminal_mwh[d.id])
                or not max(d.initial_mwh, terminal_mwh[d.id]) <= d.capacity_mwh - reserve
                for d in local.storage
            ):
                raise ValueError(
                    "candidate margin excludes the archived opening or terminal energy"
                )
            candidate = local.model_copy(
                update={
                    "storage": tuple(
                        d.model_copy(
                            update={
                                "minimum_mwh": d.minimum_mwh + reserve,
                                "capacity_mwh": d.capacity_mwh - reserve,
                                "power_mw": d.power_mw * candidate_reserve.power_fraction,
                            }
                        )
                        for d in local.storage
                    )
                }
            )
            bounds[branch_ids[root]]["reserved_storage_purchase_mwh"] = solve_slot_relaxation(
                candidate,
                demand,
                (
                    available
                    if candidate_availability_mw is None
                    else candidate_availability_mw[:, renewables].sum(axis=1)
                ),
                sample_seconds=sample_seconds,
                terminal_mwh=options["terminal_mwh"],
                minimize_cost=False,
                relax_storage_sampling=False,
                slot_minutes=minutes,
                record_storage=storage_schedules.update,
                candidate_movement_purchase_allowance_mwh=(
                    candidate_reserve.movement_purchase_allowance_mwh
                ),
            )
    return bounds


def screen(
    region_path: Path,
    *,
    separate_incomers: bool = False,
    fixed_storage_plan: Path | None = None,
    fixed_storage_context: Path | None = None,
    candidate_reserve: StorageCandidateReserve | None = None,
    causal_renewable_observations: bool = False,
) -> dict[str, object]:
    code_hash = source_digest()
    experiment_hash = sha256(Path(__file__).read_bytes()).hexdigest()
    frozen_bytes = (region_path / "frozen-input.json").read_bytes()
    run_bytes = (region_path / "result.json").read_bytes()
    frozen = FrozenFleetRun.model_validate_json(frozen_bytes)
    run = json.loads(run_bytes)
    case = frozen.case
    study = case.fleet_profile
    if study is None or len(case.network.regions) != 1:
        raise ValueError("requires a frozen single-microgrid baseline")
    if sha256(frozen.profile_json.encode()).hexdigest() != frozen.profile_sha256:
        raise ValueError("frozen profile hash mismatch")
    region = case.network.regions[0]
    name = region.id.upper()
    request = run["request"]
    policy = SecondInputPolicy(
        step_seconds=request["sample_step_seconds"], **request["disturbance"]
    )
    profile = FleetProfile(
        study,
        region,
        frozen.profile_sha256,
        frozen.pcc_target,
        case.execution_events,
        profile_energy_events(study, region.id, case.storage_energy_events),
        case.device_command_events,
    )
    operation, _, identity = prepare_local_region(profile, name, policy, cluster=False)
    history = run["local_operation"]["regions"][name]
    bill = run["execution_bill"]
    minutes = study.periods * study.step_minutes
    if len(history) != minutes or bill["metered_minutes"] != minutes or request.get("events"):
        raise ValueError("baseline must have full matched billing and no load override events")
    load: list[float] = []
    renewable: list[float] = []
    bus_loads: list[np.ndarray] = []
    device_availability: list[np.ndarray] = []
    load_error = pv_error = 0.0
    for minute, record in enumerate(history):
        samples = operation.external(minute).samples[:-1]
        if len(samples) * policy.step_seconds != 60:
            raise ValueError(f"minute {minute + 1} does not have full billing sample coverage")
        demand = fsum(fsum(sample.load_p_mw) for sample in samples) / len(samples)
        pv = fsum(fsum(sample.available_mw[i] for i in operation.pv) for sample in samples) / len(
            samples
        )
        wind = fsum(
            fsum(sample.available_mw[i] for i in operation.wind) for sample in samples
        ) / len(samples)
        load_error = max(load_error, abs(demand - record["load_mw"]))
        pv_error = max(pv_error, abs(pv - record["pv_available_mw"]))
        load.append(demand)
        renewable.append(pv + wind)
        bus_loads.append(np.asarray([sample.load_p_mw for sample in samples]).mean(axis=0))
        device_availability.append(
            np.asarray([sample.available_mw for sample in samples]).mean(axis=0)
        )
    if max(load_error, pv_error) > 1e-9:
        raise ValueError(
            "regenerated input samples do not match the baseline demand or PV availability"
        )

    slot_load = np.asarray(load).reshape(study.periods, study.step_minutes).mean(axis=1)
    slot_renewable = np.asarray(renewable).reshape(study.periods, study.step_minutes).mean(axis=1)
    bus_slots = np.asarray(bus_loads).reshape(study.periods, study.step_minutes, -1).mean(axis=1)
    device_slots = (
        np.asarray(device_availability).reshape(study.periods, study.step_minutes, -1).mean(axis=1)
    )
    branch_losses = minimum_branch_losses_mw(operation, bus_slots, device_slots)
    loss_floor = np.maximum(0, branch_losses.sum(axis=1) - 1e-9)
    criteria: StorageRelaxationOptions = {
        "sample_seconds": policy.step_seconds,
        "terminal_mwh": history[-1]["storage_mwh"],
        "relax_storage_sampling": True,
        "slot_minutes": study.step_minutes,
    }
    quantity = solve_slot_relaxation(
        study, slot_load, slot_renewable, minimize_cost=False, **criteria
    )
    cost = solve_slot_relaxation(study, slot_load, slot_renewable, minimize_cost=True, **criteria)
    line_quantity = solve_slot_relaxation(
        study,
        slot_load + loss_floor,
        slot_renewable,
        minimize_cost=False,
        **criteria,
    )
    line_cost = solve_slot_relaxation(
        study,
        slot_load + loss_floor,
        slot_renewable,
        minimize_cost=True,
        **criteria,
    )
    purchase_baseline, cost_baseline = (
        bill["full_period_purchased_mwh"],
        bill["full_period_cost_cny"],
    )
    report: dict[str, object] = {
        "region": name,
        "code_sha256": code_hash,
        "experiment_sha256": experiment_hash,
        "runtime": research_runtime(),
        "frozen_input_sha256": sha256(frozen_bytes).hexdigest(),
        "baseline_result_sha256": sha256(run_bytes).hexdigest(),
        "samples": minutes * 60 // policy.step_seconds,
        "max_load_mean_difference_mw": load_error,
        "max_pv_mean_difference_mw": pv_error,
        "baseline_purchase_mwh": purchase_baseline,
        "baseline_cost_cny": cost_baseline,
        "lossless_lower_bound_purchase_mwh": quantity,
        "lossless_lower_bound_cost_cny": cost,
        "maximum_purchase_reduction_fraction": 1 - quantity / purchase_baseline,
        "maximum_cost_reduction_fraction": 1 - cost / cost_baseline,
        "minimum_series_loss_mwh": float(loss_floor.sum()) * study.step_minutes / 60,
        "series_loss_lower_bound_purchase_mwh": line_quantity,
        "series_loss_lower_bound_cost_cny": line_cost,
        "maximum_purchase_reduction_with_series_loss_fraction": 1
        - line_quantity / purchase_baseline,
        "maximum_cost_reduction_with_series_loss_fraction": 1 - line_cost / cost_baseline,
    }
    if separate_incomers:
        storage_schedules: dict[str, SlotStorageSchedule] = {}
        incomers = separate_incomer_bounds(
            operation,
            study,
            identity.branch_ids,
            bus_slots,
            device_slots,
            branch_losses,
            history[-1]["storage_mwh"],
            policy.step_seconds,
            storage_schedules,
            candidate_reserve,
        )
        bound = nextafter(fsum(row["purchase_mwh"] for row in incomers.values()), -inf)
        idle_bound = nextafter(
            fsum(row["idle_storage_purchase_mwh"] for row in incomers.values()), -inf
        )
        report.update(
            {
                "separate_incomer_lower_bounds": incomers,
                "no_incomer_backfeed_lower_bound_purchase_mwh": bound,
                "maximum_purchase_reduction_with_no_incomer_backfeed_fraction": 1
                - bound / purchase_baseline,
                "no_incomer_backfeed_idle_storage_lower_bound_purchase_mwh": idle_bound,
                "maximum_purchase_reduction_with_no_incomer_backfeed_and_idle_storage_fraction": 1
                - idle_bound / purchase_baseline,
                "relaxed_storage_slot_minutes": study.step_minutes,
                "storage_candidate_reserve": asdict(candidate_reserve)
                if candidate_reserve
                else None,
                "relaxed_storage_schedule": {
                    key: asdict(schedule) for key, schedule in storage_schedules.items()
                },
            }
        )
    if fixed_storage_plan is not None and fixed_storage_context is not None:
        report["fixed_storage_bounds"] = fixed_storage_bounds(
            operation,
            identity.branch_ids,
            fixed_storage_plan,
            sha256(run_bytes).hexdigest(),
            sha256(frozen_bytes).hexdigest(),
            fixed_storage_context,
            history[-1]["storage_mwh"],
            candidate_reserve,
            causal_renewable_observations=causal_renewable_observations,
        )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("regions", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--separate-incomers", action="store_true")
    parser.add_argument("--fixed-storage-plan", type=Path)
    parser.add_argument("--fixed-storage-context", type=Path)
    parser.add_argument("--candidate-storage-energy-margin-mwh", type=float)
    parser.add_argument("--candidate-storage-power-fraction", type=float, default=1.0)
    parser.add_argument("--candidate-movement-purchase-allowance-mwh", type=float)
    parser.add_argument("--firm-storage-slot-minutes", type=int)
    parser.add_argument("--candidate-renewable-response", action="store_true")
    parser.add_argument("--causal-renewable-observations", action="store_true")
    args = parser.parse_args()
    if bool(args.fixed_storage_plan) != bool(args.fixed_storage_context):
        parser.error("fixed storage plan and matched opening context must be supplied together")
    if args.causal_renewable_observations and args.fixed_storage_plan is None:
        parser.error(
            "causal availability screening requires a fixed storage plan and opening context"
        )
    reserve = None
    allowance: float | None = args.candidate_movement_purchase_allowance_mwh
    slot_minutes: int | None = args.firm_storage_slot_minutes
    if args.candidate_renewable_response and (
        args.fixed_storage_plan is None or args.candidate_storage_energy_margin_mwh is None
    ):
        parser.error(
            "renewable response planning requires a firm availability plan and candidate margin"
        )
    if slot_minutes is not None and (
        slot_minutes <= 0
        or args.fixed_storage_plan is None
        or args.candidate_storage_energy_margin_mwh is None
    ):
        parser.error(
            "finer storage slots require the firm availability plan and a candidate margin"
        )
    if allowance is not None and (
        args.candidate_storage_energy_margin_mwh is None or not 0 <= allowance < inf
    ):
        parser.error("storage smoothing requires a candidate inventory margin and finite allowance")
    if args.candidate_storage_energy_margin_mwh is not None:
        margin = args.candidate_storage_energy_margin_mwh
        fraction = args.candidate_storage_power_fraction
        if not args.separate_incomers or not 0 <= margin < inf or not 0 < fraction <= 1:
            parser.error("candidate margin requires incomer analysis and finite storage limits")
        reserve = StorageCandidateReserve(
            margin, fraction, allowance, slot_minutes, bool(args.candidate_renewable_response)
        )
    results: list[dict[str, object]] = []
    for path in args.regions:
        row = screen(
            path,
            separate_incomers=args.separate_incomers,
            fixed_storage_plan=args.fixed_storage_plan,
            fixed_storage_context=args.fixed_storage_context,
            candidate_reserve=reserve,
            causal_renewable_observations=args.causal_renewable_observations,
        )
        summary = {key: value for key, value in row.items() if key != "relaxed_storage_schedule"}
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        results.append(row)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(results, file, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
