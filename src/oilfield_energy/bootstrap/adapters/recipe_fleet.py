"""Project historically saved research recipes into executable device-ID profiles."""

from collections.abc import Mapping
from dataclasses import replace

import numpy as np
from numpy.typing import NDArray
from pydantic import TypeAdapter

from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import ResearchCase
from oilfield_energy.workflows.research_case.contracts_fleet import (
    FleetClusterLimits,
    ProfileRenewable,
    ProfileStorage,
    ProfileSvg,
    SingleFleetProfile,
)
from oilfield_energy.workflows.research_case.contracts_inventory import (
    InstalledResource,
    InventoryBranch,
    InventoryNode,
    InventoryRegion,
    InventorySource,
    NetworkInventory,
    NetworkResearchCase,
)

from .project_dataset import load_dataset
from .research_case import compile_case
from .single_fleet_input import (
    FleetAsset,
    FleetBranch,
    FleetBus,
    FleetProfile,
    FleetRegion,
)


def uses_recipe_fleet(request: Mapping[str, object], pcc_target: object) -> bool:
    return (
        request.get("scenario_type", "single_microgrid") == "single_microgrid"
        and request.get("single_research") is None
        and (pcc_target is not None or request.get("single_boundary") is None)
    )


def packaged_single_profile(region: str, periods: int) -> FleetProfile:
    """Select a prefix of the packaged case on its native quarter-hour clock."""
    dataset, digest = load_dataset()
    spec = next((spec for spec in dataset.regions if spec.region_id == region), None)
    if spec is None or not 1 <= periods <= spec.intervals:
        raise ValueError(
            "packaged single simulation needs a known region and 1 to 96 quarter-hour intervals"
        )
    recipe = ResearchCase(
        version="research-case-v1",
        title=f"{region} 单微网",
        template_sha256=digest,
        regions=(spec,),
        cluster_import_limit_mw=dataset.cluster_import_limit_mw,
    )
    _, profile = compile_recipe_profiles(recipe, digest)[0]
    study = profile.study.model_copy(
        update={
            "p_load_mw": profile.study.p_load_mw[:periods],
            "q_load_mvar": profile.study.q_load_mvar[:periods],
            "purchase_price": profile.study.purchase_price[:periods],
            "wind": tuple(
                r.model_copy(update={"available_mw": r.available_mw[:periods]})
                for r in profile.study.wind
            ),
            "pv": tuple(
                r.model_copy(update={"available_mw": r.available_mw[:periods]})
                for r in profile.study.pv
            ),
        }
    )
    return replace(
        profile,
        study=study,
        storage_energy_events=profile_energy_events(study, profile.region.id, None),
    )


def compile_recipe_profiles(
    saved: ResearchCase,
    revision: str,
) -> tuple[tuple[str, FleetProfile], ...]:
    case = compile_case(saved)
    by_region = {spec.region_id: spec for spec in saved.regions}
    profiles: list[tuple[str, FleetProfile]] = []
    for grid in case.microgrids:
        spec = by_region[grid.name]
        model = grid.network_model_v2
        if model is None:
            raise ValueError("the research recipe is missing its validated network")
        price = tuple(float(v) for v in case.price_cny_per_mwh)
        p, q = grid.load_p_mw, grid.load_q_mvar
        identity = FleetRegion(
            id=grid.name,
            nodes=tuple(
                FleetBus(bus.bus_id, bus.name, bus.nominal_voltage_kv) for bus in model.buses
            ),
            branches=tuple(
                FleetBranch(branch.from_bus_id, branch.to_bus_id) for branch in model.branches
            ),
            resources=tuple(
                FleetAsset(
                    id=device.resource_id,
                    name=device.resource_id,
                    node=device.bus_id,
                    kind=device.kind,
                    capacity=(
                        device.p_max_mw * 1000
                        if device.kind == "pv"
                        else device.q_max_mvar
                        if device.kind == "svg"
                        else device.p_max_mw
                    ),
                    energy_mwh=spec.storage.energy_mwh if device.kind == "storage" else None,
                )
                for device in spec.resources
                if device.resource_id not in saved.disabled_resources
                and (
                    device.kind not in ("wind", "pv")
                    or device.bus_id
                    in (grid.wind_available_mw if device.kind == "wind" else grid.pv_available_mw)
                )
            ),
        )
        devices = {device.resource_id: device for device in spec.resources}
        wind = tuple(
            ProfileRenewable(
                id=r.id,
                bus=r.node,
                available_mw=tuple(float(v) for v in grid.wind_available_mw[r.node]),
                apparent_mva=devices[r.id].s_max_mva,
                reactive_limit_mvar=devices[r.id].q_max_mvar,
                reactive_over_active=(grid.wind_q_abs_over_p_max or {}).get(r.node),
            )
            for r in identity.resources
            if r.kind == "wind"
        )
        pv = tuple(
            ProfileRenewable(
                id=r.id,
                bus=r.node,
                available_mw=tuple(float(v) for v in grid.pv_available_mw[r.node]),
                apparent_mva=devices[r.id].s_max_mva,
                reactive_limit_mvar=devices[r.id].q_max_mvar,
            )
            for r in identity.resources
            if r.kind == "pv"
        )
        storage = tuple(
            ProfileStorage(
                id=r.id,
                bus=r.node,
                power_mw=grid.storage.p_max_mw,
                capacity_mwh=grid.storage.e_max_mwh,
                initial_mwh=grid.storage.e_initial_mwh,
                terminal_mwh=grid.storage.e_terminal_mwh,
                minimum_mwh=grid.storage.e_min_mwh,
                eta_charge=grid.storage.eta_charge,
                eta_discharge=grid.storage.eta_discharge,
                apparent_mva=devices[r.id].s_max_mva,
                reactive_limit_mvar=devices[r.id].q_max_mvar,
            )
            for r in identity.resources
            if r.kind == "storage"
        )
        svg = tuple(
            ProfileSvg(
                id=r.id,
                bus=r.node,
                s_mva=devices[r.id].s_max_mva,
                low_mvar=grid.svg_q_min_mvar,
                high_mvar=grid.svg_q_max_mvar,
            )
            for r in identity.resources
            if r.kind == "svg"
        )
        buses = tuple(bus.bus_id for bus in model.buses)

        def loads(values: Mapping[str, NDArray[np.generic]]) -> tuple[tuple[float, ...], ...]:
            return tuple(
                tuple(float(values[bus][i]) if bus in values else 0.0 for bus in buses)
                for i in range(len(price))
            )

        profile = SingleFleetProfile(
            start=spec.start,
            step_minutes=spec.interval_minutes,
            network=TypeAdapter(type(model)).dump_python(model, mode="json"),
            wind=wind,
            pv=pv,
            storage=storage,
            svg=svg,
            p_load_mw=loads(p),
            q_load_mvar=loads(q),
            purchase_price=price,
            min_voltage_pu=grid.voltage_min_pu,
            max_voltage_pu=grid.voltage_max_pu,
            pcc_min_mw=grid.p_grid_min_mw,
            pcc_max_mw=grid.p_grid_max_mw,
            min_power_factor=spec.pf_min,
            storage_throughput_cny_per_mwh=case.assumptions.storage_degradation_cny_per_mwh,
            safe_start=True,
            forecast_interpolation="linear",
            terminal_energy_tolerance_mwh=case.assumptions.terminal_energy_tolerance_mwh,
            rolling_horizon_intervals=spec.rolling_horizon_intervals,
            assumptions={"来源": f"由已保存的研发算例 {revision} 的接线、装机和预测输入计算。"},
        )
        profiles.append((grid.name, FleetProfile(profile, identity, revision)))
    return tuple(profiles)


def executable_recipe(saved: ResearchCase, revision: str) -> NetworkResearchCase:
    compiled = compile_recipe_profiles(saved, revision)
    regions: list[InventoryRegion] = []
    for (_, profile), spec in zip(compiled, saved.regions, strict=True):
        identity = profile.region
        assert isinstance(identity, FleetRegion)
        title = getattr(spec, "region_name", identity.id)
        network = profile.study.network
        branches = network.get("branches")
        if not isinstance(branches, list):
            raise ValueError("compiled network is missing its branch inventory")
        regions.append(
            InventoryRegion(
                id=identity.id,
                title=title,
                boundary="研发算例声明的运行边界",
                notes=[],
                nodes=[
                    InventoryNode(
                        id=node.id,
                        station=title,
                        name=node.name,
                        voltage_kv=node.voltage_kv,
                        external=node.id == network["pcc_bus_id"],
                    )
                    for node in identity.nodes
                ],
                branches=[
                    InventoryBranch.model_validate(
                        {
                            "name": branch["branch_id"],
                            "start": branch["from_bus_id"],
                            "end": branch["to_bus_id"],
                            "rating_mva": branch.get("s_max_mva"),
                            "source": "原研发算例接线",
                        }
                    )
                    for branch in branches
                    if isinstance(branch, dict)
                ],
                resources=[
                    InstalledResource(
                        id=d.id,
                        name=d.name,
                        node=d.node,
                        kind=d.kind,
                        capacity=d.capacity,
                        energy_mwh=d.energy_mwh,
                        source="原研发算例设备",
                    )
                    for d in identity.resources
                ],
                impedances=[],
                meters=[],
                diagram_caption="研发算例单线图",
                diagram_width=1,
                diagram_height=1,
            )
        )
    studies = {name: profile.study for name, profile in compiled}
    cluster = len(regions) > 1
    return NetworkResearchCase(
        version="research-network-v1",
        title=saved.title,
        network=NetworkInventory(
            version="network-inventory-v1",
            title=saved.title,
            members=list(studies),
            regions=regions,
            ties=[],
            sources=[InventorySource(filename="研发算例输入", sha256=revision)],
        ),
        member_cases=[],
        fleet_profile=None if cluster else next(iter(studies.values())),
        region_profiles=studies if cluster else {},
        cluster_limits=(
            FleetClusterLimits(
                import_limit_mw=saved.cluster_import_limit_mw,
                min_power_factor=0.95,
                source="原研发算例集群受电上限",
            )
            if cluster
            else None
        ),
        portable=True,
        source_recipe_sha256=revision,
    )
