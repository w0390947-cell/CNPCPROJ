"""Publish the Yan'an optimized cluster's independent Huaziping startup profile."""

import argparse
from pathlib import Path

from oilfield_energy.bootstrap.adapters.research_catalog import ResearchCatalog, freeze_network
from oilfield_energy.bootstrap.adapters.single_fleet_input import verify_fleet_profile
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts_inventory import (
    EmbeddedMemberSource,
    NetworkResearchCase,
)


def install(directory: Path) -> str:
    catalog = ResearchCatalog(directory)
    entry = next((e for e in catalog.network_entries() if e.title == "延安区域微电网集群"), None)
    if entry is None:
        raise ValueError("找不到延安优化集群")
    case = catalog.network_revision(entry.case_id, entry.input_sha256)
    if case is None or case.cluster_limits is None or len(case.network.regions) != 6:
        raise ValueError("延安优化集群缺少六区输入")

    # The editor also embeds member profiles for cluster-only changes. Preserve
    # the member provenance and the effective per-region energy events.
    profiles = dict(case.region_profiles or {})
    sources = list(case.member_sources)
    energy_events = list(case.storage_energy_events or ())
    for region, pin in zip(case.network.regions, case.member_cases):
        member = catalog.network_revision(pin.case_id, pin.input_sha256)
        if member is None or member.fleet_profile is None or member.network.regions != [region]:
            raise ValueError(f"无法读取集群成员 {region.id} 的冻结输入")
        profiles[region.id] = member.fleet_profile
        sources.append(EmbeddedMemberSource(
            region=region.id, case_id=pin.case_id, input_sha256=pin.input_sha256, title=member.title,
        ))
        if case.storage_energy_events is None:
            energy_events.extend(profile_energy_events(
                member.fleet_profile, region.id, member.storage_energy_events,
            ))

    study = profiles["huaziping"]
    if study.local_rules or "svg_hz" not in {svg.id for svg in study.svg}:
        raise ValueError("化子坪集群成员须包含可优化的 SVG")
    profiles["huaziping"] = study.model_copy(update={
        "svg": tuple(
            svg.model_copy(update={"startup_mvar": None})
            if svg.id == "svg_hz" and svg.initial_q is None and svg.startup_mvar == 0 else svg
            for svg in study.svg
        ),
        "assumptions": {
            **study.assumptions,
            "SVG 容量与启动": (
                "SVG 按 ±额定容量建模。此优化集群成员的初始无功由启动校核计算。"
                "若填写实测或指定出力，则按填写值校核。"
            ),
        },
    })
    updated = NetworkResearchCase.model_validate({
        **case.model_dump(),
        "cluster_limits": case.cluster_limits.model_copy(update={"backup_mode": "finite_study"}),
        "member_cases": [],
        "region_profiles": profiles,
        "member_sources": tuple(sources),
        "storage_energy_events": tuple(energy_events),
    })
    for region in case.network.regions:
        verify_fleet_profile(profiles[region.id], region)
    catalog.attach_network_profiles(((entry.case_id, entry.input_sha256, updated),))
    return freeze_network(updated)[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    print(install(parser.parse_args().catalog))
