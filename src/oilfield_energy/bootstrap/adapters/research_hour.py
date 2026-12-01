"""Compose interval planning and independent AC and energy replay."""

from collections import Counter
from fractions import Fraction
from hashlib import sha256
from math import hypot

import numpy as np

from oilfield_energy.modules.dispatch.adapters.interval_scip import solve_intervals
from oilfield_energy.modules.dispatch.contracts import (
    IntervalBranch,
    IntervalDispatchInput,
    IntervalRenewable,
    IntervalStorage,
)
from oilfield_energy.modules.resources.api import linear_storage_energy
from oilfield_energy.modules.resources.contracts import StorageEnergyParameters
from oilfield_energy.workflows.research_case.contracts_hour import (
    FrozenHourRun,
    HourStorageSchedule,
    HourStudyInput,
    HourStudyResult,
)
from oilfield_energy.workflows.research_case.contracts_inventory import (
    NetworkResearchCase,
)

from .research_case import inspect_hour_flow, resolve_hour_network
from .runtime_versions import research_runtime
from .source_snapshot import source_digest


def run_frozen_hour(envelope: dict) -> HourStudyResult:
    frozen = FrozenHourRun.model_validate(envelope)
    raw = frozen.study_json.encode("utf-8")
    if (
        sha256(raw).hexdigest() != frozen.study_input_sha256
        or frozen.code_sha256 != source_digest()
        or frozen.runtime_versions != research_runtime()
    ):
        raise ValueError("小时验证的输入、代码或运行环境与提交时不一致")
    return run_hour_study(
        HourStudyInput.model_validate_json(raw), frozen.study_input_sha256
    )


def verify_hour_inventory(study: HourStudyInput, source: NetworkResearchCase) -> None:
    if len(source.network.regions) != 1:
        raise ValueError("小时验证需要独立的单微网算例")
    region = source.network.regions[0]
    network_buses = study.network.get("buses")
    network_branches = study.network.get("branches")
    if not isinstance(network_buses, list) or not isinstance(network_branches, list):
        raise ValueError("小时验证需要母线和支路列表")
    archived_nodes = {item.id: item for item in region.nodes}
    included_nodes = set()
    for bus in network_buses:
        if not isinstance(bus, dict) or not isinstance(bus.get("bus_id"), str):
            raise ValueError("小时验证需要明确的母线编号")
        node = archived_nodes.get(bus["bus_id"])
        if node is None or node.voltage_kv != bus.get("nominal_voltage_kv"):
            raise ValueError("母线与原算例的电压或编号不一致")
        included_nodes.add(bus["bus_id"])
    if (
        len(included_nodes) != len(network_buses)
        or included_nodes.intersection(n.id for n in study.excluded_nodes)
        or included_nodes.union(n.id for n in study.excluded_nodes)
        != archived_nodes.keys()
        or any(n != archived_nodes.get(n.id) for n in study.excluded_nodes)
    ):
        raise ValueError("原算例的母线须分别列为纳入和排除")
    inventory_edges = Counter(frozenset((b.start, b.end)) for b in region.branches)
    supplied_edges = Counter()
    for branch in network_branches:
        if not isinstance(branch, dict):
            raise ValueError("小时验证的支路须列出端点")
        first, second = branch.get("from_bus_id"), branch.get("to_bus_id")
        if not isinstance(first, str) or not isinstance(second, str):
            raise ValueError("小时验证的支路须列出端点")
        supplied_edges[frozenset((first, second))] += 1
    if supplied_edges != inventory_edges:
        raise ValueError("小时验证的支路清单与原算例不一致")
    inputs_by_kind = {"wind": study.wind, "pv": study.pv, "storage": study.storage}
    for kind, supplied in inputs_by_kind.items():
        installed = {
            device.id: device for device in region.resources if device.kind == kind
        }
        if (
            len(supplied) != len(installed)
            or {item.id for item in supplied} != installed.keys()
        ):
            raise ValueError(f"{kind} 输入须逐一对应算例中的设备")
        for item in supplied:
            if installed[item.id].node != item.bus:
                raise ValueError(f"{item.id} 的接入点与已保存算例不一致")
    installed = {device.id: device for device in region.resources}
    for item in study.storage:
        device = installed[item.id]
        if item.power_mw != device.capacity or item.capacity_mwh != device.energy_mwh:
            raise ValueError(f"{item.id} 的装机与算例不一致")
    for item in (*study.wind, *study.pv):
        factor = 0.001 if installed[item.id].kind == "pv" else 1
        if max(item.available_mw) > installed[item.id].capacity * factor + 1e-9:
            raise ValueError(f"{item.id} 的可用发电功率超过额定值")
    if any(device.kind == "svg" for device in region.resources):
        raise ValueError("此小时验证仅支持风光和有功储能")


def run_hour_study(study: HourStudyInput, digest: str) -> HourStudyResult:
    network = resolve_hour_network(study.network)
    buses = tuple(bus.bus_id for bus in network.buses)
    indices = {bus: i for i, bus in enumerate(buses)}
    devices = (*study.wind, *study.pv)
    if any(device.bus not in indices for device in (*devices, *study.storage)):
        raise ValueError("小时验证的设备接入点须位于运行网络")
    if not 0 < study.min_voltage_pu <= 1 <= study.max_voltage_pu:
        raise ValueError("小时验证的电压限值必须包含 1 pu 的并网点")
    for demand in (study.p_load_mw, study.q_load_mvar):
        if any(len(row) != len(buses) for row in demand):
            raise ValueError("负荷的列与运行网络母线数不一致")
    if any(not d.minimum_mwh <= d.initial_mwh <= d.capacity_mwh for d in study.storage):
        raise ValueError("储能初始电量越界")

    p_load = np.asarray(study.p_load_mw, dtype=float)
    q_load = np.asarray(study.q_load_mvar, dtype=float)
    candidate = solve_intervals(
        IntervalDispatchInput(
            buses=buses,
            pcc=network.pcc_bus_id,
            base_mva=network.base_mva,
            branches=tuple(
                IntervalBranch(
                    b.parent, b.child, b.r_pu, b.x_pu, b.tap_ratio, b.s_max_mva
                )
                for b in network.branches
            ),
            storage=tuple(
                IntervalStorage(**device.model_dump(exclude={"name"}))
                for device in study.storage
            ),
            renewables=tuple(
                IntervalRenewable(d.id, d.bus, d.available_mw) for d in devices
            ),
            p_load_mw=study.p_load_mw,
            q_load_mvar=study.q_load_mvar,
            purchase_price=study.purchase_price,
            step_minutes=study.step_minutes,
            min_voltage_pu=study.min_voltage_pu,
            max_voltage_pu=study.max_voltage_pu,
            pcc_max_mw=study.pcc_max_mw,
            min_power_factor=study.min_power_factor,
            storage_throughput_price=study.storage_throughput_cny_per_mwh,
            solver_seconds=study.solver_seconds,
        ),
        storage_modes={},
    )

    tolerance = 1e-5
    net = p_load.copy()
    for device in devices:
        output = np.asarray(candidate.wind_pv_mw[device.id])
        if np.any(output < -tolerance) or np.any(
            output > np.asarray(device.available_mw) + tolerance
        ):
            raise ValueError(f"{device.id} 的计划出力越界")
        net[:, indices[device.bus]] -= output
    schedules = []
    for device in study.storage:
        charge = candidate.storage_charge_mw[device.id]
        discharge = candidate.storage_discharge_mw[device.id]
        states = candidate.storage_energy_mwh[device.id]
        parameters = StorageEnergyParameters(
            study.step_minutes, device.eta_charge, device.eta_discharge
        )
        energy = Fraction(str(device.initial_mwh))
        for t, (ch, dis, state) in enumerate(
            zip(charge, discharge, states, strict=True)
        ):
            if not (
                -tolerance <= min(ch, dis) <= tolerance
                and max(ch, dis) <= device.power_mw + tolerance
                and device.minimum_mwh - tolerance
                <= state
                <= device.capacity_mwh + tolerance
            ):
                raise ValueError(f"{device.id} 的充放电或电量越界")
            p = Fraction(str(dis)) - Fraction(str(ch))
            energy += linear_storage_energy(p, p, parameters)
            if abs(float(energy) - state) > tolerance:
                raise ValueError(f"{device.id} 的电量回放与计划不一致")
            net[t, indices[device.bus]] -= float(p)
        schedules.append(
            HourStorageSchedule(
                id=device.id,
                name=device.name,
                bus=device.bus,
                initial_mwh=device.initial_mwh,
                charge_mw=charge,
                discharge_mw=discharge,
                end_mwh=states,
            )
        )
    flows = tuple(
        inspect_hour_flow(network, p, q, study)
        for p, q in zip(net, q_load, strict=True)
    )
    deviation = max(
        hypot(flow.pcc_p_mw - p, flow.pcc_q_mvar - q)
        for flow, p, q in zip(
            flows, candidate.pcc_p_mw, candidate.pcc_q_mvar, strict=True
        )
    )
    hours = study.step_minutes / 60
    cost = hours * (
        sum(
            price * flow.pcc_p_mw
            for price, flow in zip(study.purchase_price, flows, strict=True)
        )
        + study.storage_throughput_cny_per_mwh
        * sum(sum(s.charge_mw) + sum(s.discharge_mw) for s in schedules)
    )
    return HourStudyResult(
        schema_version="research-hour-result-v2",
        case_id=study.source_case_id,
        source_input_sha256=study.source_input_sha256,
        study_input_sha256=digest,
        code_sha256=source_digest(),
        runtime_versions=research_runtime(),
        start=study.start,
        step_minutes=study.step_minutes,
        dispatched_flow=flows,
        solver_status=candidate.status,
        relative_gap=candidate.relative_gap,
        objective_cny=candidate.objective_cny,
        ac_validated_cost_cny=cost,
        maximum_pcc_difference_mva=deviation,
        storage=tuple(schedules),
        renewable_mw=candidate.wind_pv_mw,
        wind_mw=tuple(
            sum(candidate.wind_pv_mw[d.id][t] for d in study.wind)
            for t in range(study.periods)
        ),
        pv_mw=tuple(
            sum(candidate.wind_pv_mw[d.id][t] for d in study.pv)
            for t in range(study.periods)
        ),
        assumptions=study.assumptions,
        passed=(
            candidate.status in {"optimal", "gaplimit"}
            and candidate.relative_gap <= 1e-5
            and deviation <= 1e-3
            and all(flow.constraints_passed for flow in flows)
        ),
    )
