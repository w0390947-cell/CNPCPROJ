"""Normalize a frozen inventory profile into the fleet execution input."""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from math import exp
from typing import Literal

from oilfield_energy.modules.dispatch.contracts import (
    IntervalBranch,
    IntervalDispatchInput,
    IntervalRenewable,
    IntervalStorage,
    IntervalSvg,
    StorageEnergyCheckpoint,
)
from oilfield_energy.modules.power_flow.contracts import (
    EnvelopeBranch,
    PowerInterval,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
    TubeCommand,
    TubeResource,
    TubeStorage,
)
from oilfield_energy.modules.studies.contracts import (
    DeviceCommandEvent, EventType, ExecutionEvent, RenewableExecutionEvent, ScenarioEvent, SecondInputPolicy,
)
from oilfield_energy.workflows.research_case.contracts_hour import HourStudyInput
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile, StorageEnergyEvent
from oilfield_energy.workflows.research_case.contracts_inventory import InventoryRegion
from oilfield_energy.workflows.single_execution.contracts import (
    BoundedBusLoad,
    FirmGeneration,
    SingleForecastEnvelope,
    SingleResearchPolicy,
    TerminalEnergyTask,
    UnifiedDomain,
)

from .research_case import resolve_hour_network
from .single_interval import IntervalNumericalPorts
from .single_planning import single_execution_policy


@dataclass(frozen=True)
class FleetBus:
    id: str
    name: str
    voltage_kv: float | None


@dataclass(frozen=True)
class FleetBranch:
    start: str
    end: str


@dataclass(frozen=True)
class FleetAsset:
    id: str
    name: str
    node: str
    kind: Literal["wind", "pv", "storage", "svg"]
    capacity: float
    energy_mwh: float | None = None


@dataclass(frozen=True)
class FleetRegion:
    id: str
    nodes: tuple[FleetBus, ...]
    branches: tuple[FleetBranch, ...]
    resources: tuple[FleetAsset, ...]


@dataclass(frozen=True)
class FleetProfile:
    study: SingleFleetProfile
    region: InventoryRegion | FleetRegion
    revision: str
    pcc_target: tuple[float, float] | None = None
    execution_events: tuple[ExecutionEvent, ...] = ()
    storage_energy_events: tuple[StorageEnergyEvent, ...] | None = None
    device_command_events: tuple[DeviceCommandEvent, ...] = ()

    def energy_events(self) -> tuple[StorageEnergyEvent, ...]:
        return profile_energy_events(self.study, self.region.id, self.storage_energy_events)

    def billing_inputs(self, sampling: SecondInputPolicy, events: tuple[ScenarioEvent, ...] | list[ScenarioEvent]) -> str:
        """Identify the common experiment inputs, independent of operating strategy."""
        inputs = {
            "region": self.region.id,
            "study": self.study.model_dump(mode="json", exclude={"local_rules", "assumptions"}),
            "sampling": sampling.model_dump(mode="json"),
            "events": [e.model_dump(mode="json") for e in events],
            "execution_events": [e.model_dump(mode="json") for e in self.execution_events],
            "energy_events": [e.model_dump(mode="json") for e in self.energy_events()],
            "commands": [e.model_dump(mode="json") for e in self.device_command_events],
        }
        return sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_execution_events(
    study: SingleFleetProfile, region: str, events: tuple[ExecutionEvent, ...],
) -> None:
    for event in events:
        if event.target != region:
            continue
        if event.end_second > study.periods * study.step_minutes * 60:
            raise ValueError(f"执行事件 {event.event_id} 超出算例时域")
        if isinstance(event, RenewableExecutionEvent):
            devices = study.wind if event.resource_kind == "wind" else study.pv
            if not any(event.device_id in (None, item.id) for item in devices):
                raise ValueError(f"执行事件 {event.event_id} 的目标设备不存在或类型不符")


def validate_device_command_events(
    study: SingleFleetProfile, region: str, events: tuple[DeviceCommandEvent, ...],
) -> None:
    devices = {d.id for d in (*study.wind, *study.pv, *study.storage, *study.svg)}
    for event in events:
        if event.target == region:
            if event.end_minute > study.periods * study.step_minutes:
                raise ValueError(f"设备指令 {event.event_id} 的有效期超出算例时域")
            if event.device_id not in devices:
                raise ValueError(f"设备指令 {event.event_id} 的目标设备不存在")


def profile_load_events(
    study: SingleFleetProfile, region: str, events: list[ScenarioEvent]
) -> SingleFleetProfile:
    applicable = tuple(event for event in events if event.target == region)
    if not applicable:
        return study
    start = study.start.hour * 60 + study.start.minute
    ticks = range(start, start + study.periods * study.step_minutes, study.step_minutes)
    windows = [(event, *event.clock_window(start)) for event in applicable]
    for event, begin, end in windows:
        if (
            event.event_type not in (EventType.LOAD_DROP, EventType.LOAD_SURGE)
            or begin < ticks.start
            or end > ticks.stop
            or not any(begin <= minute < end for minute in ticks)
        ):
            raise ValueError(f"事件 {event.event_id} 超出运行类型或时间范围")

    def adjust(series: tuple[tuple[float, ...], ...]) -> tuple[tuple[float, ...], ...]:
        scaled = list(series)
        for event, begin, end in windows:
            for index, minute in enumerate(ticks):
                if begin <= minute < end:
                    scaled[index] = tuple(value * event.magnitude for value in scaled[index])
        return tuple(scaled)

    return study.model_copy(update={
        "p_load_mw": adjust(study.p_load_mw),
        "q_load_mvar": adjust(study.q_load_mvar),
    })


@dataclass(frozen=True)
class FleetNetworkIdentity:
    bus_ids: tuple[str, ...]
    branch_ids: tuple[str, ...]
    branch_kinds: tuple[str, ...]


def fleet_from_hour(study: HourStudyInput) -> SingleFleetProfile:
    raw = study.model_dump(mode="json", include=set(SingleFleetProfile.model_fields))
    raw.pop("schema_version", None)
    for kind in ("wind", "pv", "storage"):
        raw[kind] = tuple(
            {k: v for k, v in item.items() if k != "name"} for item in raw[kind]
        )
    return SingleFleetProfile.model_validate(
        {
            **raw,
            "excluded_bus_ids": tuple(n.id for n in study.excluded_nodes),
        }
    )


def verify_fleet_profile(study: SingleFleetProfile, region: InventoryRegion | FleetRegion) -> None:
    buses = study.network.get("buses")
    branches = study.network.get("branches")
    if not isinstance(buses, list) or not isinstance(branches, list):
        raise ValueError("the executable profile needs a bus and branch inventory")
    declared = {b.id: b.voltage_kv for b in region.nodes}
    included = {}
    for bus in buses:
        if not isinstance(bus, dict):
            raise ValueError("profile bus is not a network object")
        key = bus.get("bus_id")
        if (
            not isinstance(key, str)
            or key not in declared
            or declared[key] != bus.get("nominal_voltage_kv")
        ):
            raise ValueError(
                "profile bus voltage or identity differs from the inventory"
            )
        included[key] = bus["nominal_voltage_kv"]
    supplied = Counter()
    for branch in branches:
        if not isinstance(branch, dict):
            raise ValueError("profile branch is not a network object")
        first, last = branch.get("from_bus_id"), branch.get("to_bus_id")
        if not isinstance(first, str) or not isinstance(last, str):
            raise ValueError("profile branch requires two named endpoints")
        supplied[frozenset((first, last))] += 1
    for stub in study.isolated_branches:
        supplied[frozenset((stub.from_bus_id, stub.to_bus_id))] += 1
    if (
        len(included) != len(buses)
        or set(included) & set(study.excluded_bus_ids)
        or set(included) | set(study.excluded_bus_ids) != declared.keys()
        or supplied != Counter(frozenset((b.start, b.end)) for b in region.branches)
    ):
        raise ValueError("profile connectivity differs from the saved inventory")
    if any(len(row) != len(buses) for row in (*study.p_load_mw, *study.q_load_mvar)):
        raise ValueError("profile load columns differ from the declared bus axis")
    actual = {
        d.id: (kind, d.bus)
        for kind, devices in (
            ("wind", study.wind),
            ("pv", study.pv),
            ("storage", study.storage),
            ("svg", study.svg),
        )
        for d in devices
    }
    if actual != {r.id: (r.kind, r.node) for r in region.resources} or any(
        bus not in included for _, bus in actual.values()
    ):
        raise ValueError(
            "profile devices differ from the saved inventory or lie outside the executable network"
        )


def point(value: float) -> PowerInterval:
    return PowerInterval(low=value, high=value)


def prepare_interval_profile(
    study: SingleFleetProfile | HourStudyInput,
    region: InventoryRegion | FleetRegion,
    *,
    time_limit: float | None = None,
    storage_enabled: bool = True,
    energy_events: tuple[StorageEnergyEvent, ...] | None = None,
    cluster_member: bool = False,
):
    if isinstance(study, HourStudyInput):
        time_limit = study.solver_seconds if time_limit is None else time_limit
        study = fleet_from_hour(study)
    verify_fleet_profile(study, region)
    installed = {r.id: r for r in region.resources}
    resolved = resolve_hour_network(study.network, allow_shunts=True)
    buses = tuple(b.bus_id for b in resolved.buses)
    bus_index = {bus: i for i, bus in enumerate(buses)}
    network = RadialEnvelope(
        network_id=region.id,
        buses=buses,
        branches=tuple(
            EnvelopeBranch(
                parent=bus_index[b.parent],
                child=bus_index[b.child],
                r_pu=b.r_pu,
                x_pu=b.x_pu,
                tap=b.tap_ratio,
                rating_mva=b.s_max_mva,
            )
            for b in resolved.branches
        ),
        slack=bus_index[resolved.pcc_bus_id],
        base_mva=resolved.base_mva,
        slack_voltage_pu=1,
        shunt_q_mvar=tuple(resolved.shunt_q_nominal_mvar_by_bus[b] for b in buses),
        voltage_min_pu=study.min_voltage_pu,
        voltage_max_pu=study.max_voltage_pu,
        pcc_min_mw=study.pcc_min_mw,
        pcc_max_mw=study.pcc_max_mw,
        pf_min=study.min_power_factor,
        enforce_power_factor=cluster_member or not study.daily_power_factor_lines,
    )
    policy = single_execution_policy()
    dynamics = policy.dynamic_tracking
    assert dynamics is not None
    alpha = 1 - exp(-1 / dynamics.time_constant_minutes)
    pv_alpha = 1 - exp(-1 / dynamics.pv_time_constant_minutes)
    active = []
    for kind, rows in (("wind", study.wind), ("pv", study.pv)):
        total = sum(installed[d.id].capacity for d in rows)
        for device in rows:
            rating = installed[device.id]
            rated = rating.capacity / (1000 if kind == "pv" else 1)
            if (
                rating.kind != kind
                or rating.node != device.bus
                or max(device.available_mw) > rated
                or max(rated, device.reactive_limit_mvar) > (device.apparent_mva or rated)
            ):
                raise ValueError(f"frozen renewable profile does not match {device.id}")
            share = rating.capacity / total if kind == "pv" else 1 / len(rows)
            active.append(
                TubeResource(
                    resource_id=device.id,
                    bus=device.bus,
                    kind="pv" if kind == "pv" else "wind",
                    p=PowerInterval(low=0, high=rated),
                    q=PowerInterval(
                        low=0.0 if device.reactive_injection_only else -device.reactive_limit_mvar,
                        high=device.reactive_limit_mvar,
                    ),
                    s_mva=device.apparent_mva or rated,
                    q_over_p=device.reactive_over_active,
                    alpha_p=pv_alpha if kind == "pv" else alpha,
                    ramp_p_mw=dynamics.p_ramp_mw_per_minute * share,
                )
            )
    storage = study.storage if storage_enabled else ()
    for device in storage:
        rating = installed[device.id]
        if (rating.kind, rating.node, rating.capacity, rating.energy_mwh) != (
            "storage",
            device.bus,
            device.power_mw,
            device.capacity_mwh,
        ):
            raise ValueError(f"frozen storage profile does not match {device.id}")
        if max(device.power_mw, device.reactive_limit_mvar) > (device.apparent_mva or device.power_mw):
            raise ValueError(f"storage converter capacity differs from the power limits: {device.id}")
        active.append(
            TubeResource(
                resource_id=device.id,
                bus=device.bus,
                kind="storage",
                p=PowerInterval(low=-device.power_mw, high=device.power_mw),
                q=PowerInterval(low=-device.reactive_limit_mvar, high=device.reactive_limit_mvar),
                s_mva=device.apparent_mva or device.power_mw,
                alpha_p=alpha,
                ramp_p_mw=dynamics.p_ramp_mw_per_minute,
            )
        )
    for item in study.svg:
        if max(abs(item.low_mvar), abs(item.high_mvar)) > installed[item.id].capacity:
            raise ValueError(f"SVG control range exceeds installed rating: {item.id}")
        active.append(
            TubeResource(
                resource_id=item.id,
                bus=item.bus,
                kind="svg",
                p=point(0),
                q=PowerInterval(low=item.low_mvar, high=item.high_mvar),
                s_mva=item.s_mva,
                alpha_p=1,
                ramp_p_mw=0,
            )
        )
    renewable = (*study.wind, *study.pv)
    periods = tuple(
        SingleForecastEnvelope(
            loads=tuple(
                BoundedBusLoad(bus=b, p_mw=point(p), q_mvar=point(q))
                for b, p, q in zip(buses, pl, ql, strict=True)
            ),
            generation=tuple(
                FirmGeneration(resource_id=d.id, minimum_available_mw=d.available_mw[k])
                for d in renewable
            ),
        )
        for k, (pl, ql) in enumerate(
            zip(study.p_load_mw, study.q_load_mvar, strict=True)
        )
    )
    minutes = len(periods) * study.step_minutes
    forecast = tuple(periods[k // study.step_minutes] for k in range(minutes))
    research = SingleResearchPolicy(
        source=("Frozen research profile, exact held loads and availability; standard response defaults"
                if study.curve_interpolation == "hold" else
                "Frozen research profile, linearly interpolated loads and availability; standard response defaults"),
        recertify_forecast_excursions=True,
        load_relative_error=0,
        wind_nameplate_error=0,
        pv_nameplate_error=0,
        forecast_interpolation=study.curve_interpolation,
    )
    scheduled_energy = profile_energy_events(study, region.id, energy_events) if energy_events is not None else ()
    ident = sha256(
        (
            network.model_dump_json()
            + research.model_dump_json()
            + dynamics.model_dump_json()
            + "".join(period.model_dump_json() for period in periods)
            + "".join(event.model_dump_json() for event in scheduled_energy)
        ).encode("utf-8")
    ).hexdigest()
    devices = MultiDeviceModel(
        resources=tuple(active),
        alpha_q=alpha,
        aggregate_q_ramp_mvar=dynamics.q_ramp_mvar_per_minute,
        step_minutes=1,
        context_id=ident,
        settling_resolution=research.settling_resolution,
        storages=tuple(
            TubeStorage(
                resource_id=d.id,
                energy_mwh=PowerInterval(low=d.minimum_mwh, high=d.capacity_mwh),
                eta_charge=d.eta_charge,
                eta_discharge=d.eta_discharge,
            )
            for d in storage
        ),
    )
    inactive = (0.0,) * (len(storage) + len(study.svg))
    q0 = (0.0,) * (len(active) - len(study.svg))
    if study.safe_start:
        # The original recipe starts at its recovery point, with zero renewable P.
        compensation = sum(sum(row) for row in study.q_load_mvar) / len(periods) - sum(network.shunt_q_mvar)
        initial_p = terminal_p = (0.0,) * len(active)
        terminal_q = q0 + tuple(min(r.high_mvar, max(r.low_mvar, compensation)) for r in study.svg)
    else:
        initial_p = tuple(d.available_mw[0] for d in renewable) + inactive
        terminal_p = tuple(min(d.available_mw) for d in renewable) + inactive
        terminal_q = q0 + tuple(d.startup_mvar if d.startup_mvar is not None
                                 else min(d.high_mvar, max(d.low_mvar, 0.0)) for d in study.svg)
    terminal = TubeCommand(p_mw=terminal_p, q_mvar=terminal_q)
    initial = MultiDeviceState(
        p_mw=initial_p,
        q_mvar=terminal_q,
        storage_energy_mwh={d.id: d.initial_mwh for d in storage},
    )
    tolerance = study.terminal_energy_tolerance_mwh
    tasks = tuple(
        TerminalEnergyTask(
            task_id=f"{region.id}:terminal-storage-energy" if len(storage) == 1 else f"{region.id}:{device.id}:terminal-energy",
            resource_id=device.id,
            deadline_step=minutes,
            energy_mwh=PowerInterval(low=max(device.minimum_mwh, target - tolerance),
                                     high=min(device.capacity_mwh, target + tolerance)),
            source="冻结算例的期末电量目标、容差及仿真结束时刻",
        )
        for device in storage if energy_events is None and (target := device.terminal_mwh) is not None
    )
    checkpoint_rows = []
    if storage_enabled and energy_events is not None:
        storage_devices = {device.id: device for device in storage}
        for event in scheduled_energy:
            device = storage_devices[event.device_id]
            checkpoint_rows.append(StorageEnergyCheckpoint(
                device.id, event.deadline_minute, max(device.minimum_mwh, event.target_mwh - event.tolerance_mwh),
                min(device.capacity_mwh, event.target_mwh + event.tolerance_mwh),
            ))
        if checkpoint_rows and all(row.minute == minutes for row in checkpoint_rows):
            tasks = tuple(
                TerminalEnergyTask(
                    task_id=event.event_id, resource_id=row.storage_id, deadline_step=row.minute,
                    energy_mwh=PowerInterval(low=row.low_mwh, high=row.high_mwh),
                    source="冻结算例编排的储能电量事件",
                )
                for event, row in zip(scheduled_energy, checkpoint_rows, strict=True)
            )
    domain = UnifiedDomain(
        version="unified-single-v9",
        research=research,
        network=network,
        devices=devices,
        forecasts=forecast,
        terminal_command=terminal,
        p_band_mw=policy.p_tracking_tolerance_mw,
        q_band_mvar=policy.q_tracking_tolerance_mvar,
        response_steps=dynamics.maximum_response_minutes,
        context_id=ident,
        energy_task=tasks[0] if tasks else None,
        additional_energy_tasks=tasks[1:],
    )
    inputs = IntervalDispatchInput(
        buses=buses,
        pcc=resolved.pcc_bus_id,
        base_mva=resolved.base_mva,
        branches=tuple(
            IntervalBranch(b.parent, b.child, b.r_pu, b.x_pu, b.tap_ratio, b.s_max_mva)
            for b in resolved.branches
        ),
        storage=tuple(IntervalStorage(
            **{**d.model_dump(exclude={"initial_p", "initial_q"}),
               "terminal_mwh": d.terminal_mwh if energy_events is None else None,
               "apparent_mva": d.apparent_mva or d.power_mw},
        ) for d in storage),
        renewables=tuple(
            IntervalRenewable(
                d.id, d.bus, d.available_mw, d.apparent_mva or installed[d.id].capacity / (1000 if installed[d.id].kind == "pv" else 1),
                d.reactive_limit_mvar, d.reactive_over_active,
                reactive_injection_only=d.reactive_injection_only,
            ) for d in renewable
        ),
        svgs=tuple(
            IntervalSvg(d.id, d.bus, d.low_mvar, d.high_mvar, d.s_mva)
            for d in study.svg
        ),
        p_load_mw=study.p_load_mw,
        q_load_mvar=study.q_load_mvar,
        purchase_price=study.purchase_price,
        step_minutes=study.step_minutes,
        terminal_energy_tolerance_mwh=study.terminal_energy_tolerance_mwh,
        storage_checkpoints=tuple(checkpoint_rows),
        min_voltage_pu=study.min_voltage_pu,
        max_voltage_pu=study.max_voltage_pu,
        pcc_max_mw=study.pcc_max_mw,
        pcc_min_mw=study.pcc_min_mw,
        shunt_q_mvar=network.shunt_q_mvar,
        min_power_factor=study.min_power_factor,
        enforce_power_factor=network.enforce_power_factor,
        storage_throughput_price=study.storage_throughput_cny_per_mwh,
        solver_seconds=60.0 if time_limit is None else time_limit,
    )
    identity = FleetNetworkIdentity(
        bus_ids=buses,
        branch_ids=tuple(b.branch_id for b in resolved.branches),
        branch_kinds=tuple(b.kind.value for b in resolved.branches),
    )
    return initial, IntervalNumericalPorts(domain, inputs, region.id), identity
