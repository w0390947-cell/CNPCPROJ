"""Prepare a traceable first research profile for an incomplete inventory."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from math import acos, tan

from pydantic import JsonValue

from oilfield_energy.workflows.research_case.contracts_fleet import (
    ProfileRenewable,
    ProfileStorage,
    ProfileSvg,
    SingleFleetProfile,
)
from oilfield_energy.workflows.research_case.contracts_inventory import (
    InventoryBranch,
    InventoryNode,
    InventoryRegion,
)

from .simulation_case import default_purchase_prices, profile_clock_hours


@dataclass(frozen=True)
class InventoryBaseline:
    """Defaults for an explicitly synthetic, fixed-topology commissioning run."""

    start: datetime
    periods: int = 4
    base_mva: float = 10.0
    missing_r_pu: float = 0.003
    missing_x_pu: float = 0.005
    demand_per_bus_mw: float = 0.04
    residual_load_pf: float = 0.98
    renewable_fraction: float = 0.25
    initial_storage_fraction: float = 0.5
    minimum_storage_fraction: float = 0.1
    storage_efficiency: float = 0.95


def _boundary(nodes: Iterable[InventoryNode]) -> InventoryNode:
    return max(nodes, key=lambda node: (node.external, node.voltage_kv or 0.0, node.id))


def _research_tree(
    region: InventoryRegion,
) -> tuple[InventoryRegion, str, tuple[str, ...], frozenset[int]]:
    nodes = {node.id: node for node in region.nodes}
    boundary = _boundary(nodes.values())
    included = {boundary.id, *(device.node for device in region.resources)}
    for branch in region.branches:
        included.update((branch.start, branch.end))
    parents = {key: key for key in included}

    def root(key: str) -> str:
        while parents[key] != key:
            key = parents[key]
        return key

    open_lines: set[int] = set()
    for index, branch in enumerate(region.branches):
        start, end = root(branch.start), root(branch.end)
        if start == end:
            open_lines.add(index)
        else:
            parents[end] = start
    groups: dict[str, list[InventoryNode]] = {}
    for key in sorted(included):
        groups.setdefault(root(key), []).append(nodes[key])
    added = tuple(
        InventoryBranch(
            name=f"仿真假设接入 {connection.id}",
            start=boundary.id,
            end=connection.id,
            source="仿真假设：接通资料中缺少联络关系的供电分区。",
            rating_mva=None,
        )
        for key, group in groups.items()
        if key != root(boundary.id)
        for connection in (_boundary(group),)
    )
    working = region.model_copy(update={"branches": [*region.branches, *added]})
    return (
        working,
        boundary.id,
        tuple(sorted(nodes.keys() - included)),
        frozenset(open_lines),
    )


def prepare_inventory_baseline(
    region: InventoryRegion, assumptions: InventoryBaseline
) -> tuple[InventoryRegion, SingleFleetProfile]:
    """Keep sourced ratings and devices and describe each derived parameter."""
    working, pcc, excluded, open_lines = _research_tree(region)
    buses = tuple(node for node in working.nodes if node.id not in excluded)
    nodes = {node.id: node for node in buses}
    if any(node.voltage_kv is None for node in buses):
        raise ValueError("每个纳入仿真的母线须声明标称电压及其来源")
    renewable: dict[str, list[ProfileRenewable]] = {"wind": [], "pv": []}
    storage: list[ProfileStorage] = []
    svg: list[ProfileSvg] = []
    demand = dict.fromkeys(nodes, 0.0)
    for device in working.resources:
        if device.kind in ("wind", "pv"):
            mw = device.capacity / (1000 if device.kind == "pv" else 1)
            available = assumptions.renewable_fraction * mw
            renewable[device.kind].append(
                ProfileRenewable(
                    id=device.id,
                    bus=device.node,
                    available_mw=(available,) * assumptions.periods,
                )
            )
            demand[device.node] += available
        elif device.kind == "storage":
            assert device.energy_mwh is not None
            storage.append(
                ProfileStorage(
                    id=device.id,
                    bus=device.node,
                    power_mw=device.capacity,
                    capacity_mwh=device.energy_mwh,
                    initial_mwh=assumptions.initial_storage_fraction * device.energy_mwh,
                    minimum_mwh=assumptions.minimum_storage_fraction * device.energy_mwh,
                    eta_charge=assumptions.storage_efficiency,
                    eta_discharge=assumptions.storage_efficiency,
                )
            )
        else:
            svg.append(
                ProfileSvg(
                    id=device.id,
                    bus=device.node,
                    s_mva=device.capacity,
                    low_mvar=-device.capacity,
                    high_mvar=device.capacity,
                )
            )

    background = {
        key: assumptions.demand_per_bus_mw if key != pcc or len(nodes) == 1 else 0.0
        for key in nodes
    }
    q_to_p = tan(acos(assumptions.residual_load_pf))
    p_load = tuple(demand[key] + background[key] for key in nodes)
    q_load = tuple(background[key] * q_to_p for key in nodes)
    import_limit = max(assumptions.base_mva, 2 * sum(p_load))
    branches: list[JsonValue] = [
        {
            "branch_id": f"{region.id}-branch-{index + 1}",
            "from_bus_id": branch.start,
            "to_bus_id": branch.end,
            "kind": "line"
            if nodes[branch.start].voltage_kv == nodes[branch.end].voltage_kv
            else "transformer",
            "r_pu": assumptions.missing_r_pu,
            "x_pu": assumptions.missing_x_pu,
            "s_max_mva": branch.rating_mva if branch.rating_mva is not None else import_limit,
            "normally_in_service": index not in open_lines,
            "provenance": branch.source + " 电气阻抗和未记载的容量来自仿真假设。",
        }
        for index, branch in enumerate(working.branches)
    ]
    network: dict[str, JsonValue] = {
        "network_id": region.id,
        "base_mva": assumptions.base_mva,
        "pcc_bus_id": pcc,
        "buses": [
            {
                "bus_id": node.id,
                "name": node.name,
                "nominal_voltage_kv": node.voltage_kv,
            }
            for node in buses
        ],
        "branches": branches,
        "operating_modes": [{"mode_id": "research", "description": "资料推导的辐射运行方式"}],
        "default_operating_mode_id": "research",
        "provenance": {
            "source": "现场接线资料和显式仿真假设",
            "dataset_version": "inventory-research-baseline-v1",
            "synthetic": True,
        },
    }
    return working, SingleFleetProfile(
        start=assumptions.start,
        network=network,
        excluded_bus_ids=excluded,
        wind=tuple(renewable["wind"]),
        pv=tuple(renewable["pv"]),
        storage=tuple(storage),
        svg=tuple(svg),
        p_load_mw=(p_load,) * assumptions.periods,
        q_load_mvar=(q_load,) * assumptions.periods,
        purchase_price=default_purchase_prices(
            profile_clock_hours(assumptions.start, 0, assumptions.periods)
        ),
        min_voltage_pu=0.95,
        max_voltage_pu=1.05,
        pcc_max_mw=import_limit,
        min_power_factor=0.95,
        storage_throughput_cny_per_mwh=25.0,
        assumptions={
            "运行方式": f"仿真 PCC 为 {pcc}。缺失联络以有来源标记的假设支路建模。形成环路的支路在本运行方式断开。未接线且无设备的母线保留在资料中。",
            "支路": f"在 {assumptions.base_mva:g} MVA 基准上，假设 R={assumptions.missing_r_pu:g} pu、X={assumptions.missing_x_pu:g} pu。保留资料额定容量，其余取 {import_limit:g} MVA。",
            "负荷及风光": f"各非 PCC 母线假设背景有功 {assumptions.demand_per_bus_mw:g} MW，功率因数 {assumptions.residual_load_pf:g}。风光可用有功取额定值的 {assumptions.renewable_fraction:.0%}，对应母线另加等量有功负荷。",
            "储能": f"保留资料装机功率和容量。初始电量取容量的 {assumptions.initial_storage_fraction:.0%}，下限 {assumptions.minimum_storage_fraction:.0%}，充放电效率各 {assumptions.storage_efficiency:.0%}。",
            "边界": "所选起点、时域、电压和 PCC 限值以及电价与吞吐费用均为研发设定。",
        },
    )
