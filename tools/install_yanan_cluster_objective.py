"""Publish the voltage and loss objective calibrated on the Yan'an optimized cluster."""

import argparse
from pathlib import Path

from oilfield_energy.bootstrap.adapters.research_catalog import ResearchCatalog, freeze_network
from oilfield_energy.workflows.research_case.contracts_fleet import FleetNetworkObjective


CALIBRATED_INPUT = "0373849c1076042c6d0b4916dbf4d984a1536e2cd503e56615b5e14546a85cf8"
DEFAULT_OBJECTIVE = FleetNetworkObjective(
    voltage_budget_pu2=0.015,
    rolling_horizon_intervals=1,
    source="延安六区 12:30 与 18:00 短窗口独立交流复算，详见 docs/modeling/yanan-cluster-objectives.md。",
)


def install(directory: Path) -> str:
    catalog = ResearchCatalog(directory)
    entry = next((row for row in catalog.network_entries() if row.title == "延安区域微电网集群"), None)
    if entry is None:
        raise ValueError("找不到延安优化集群")
    case = catalog.network_revision(entry.case_id, entry.input_sha256)
    if case is None or case.cluster_limits is None or len(case.region_profiles or {}) != 6:
        raise ValueError("延安优化集群缺少已冻结的六区输入")
    limits = case.cluster_limits
    if limits.network_objective == DEFAULT_OBJECTIVE:
        return entry.input_sha256
    if entry.input_sha256 != CALIBRATED_INPUT:
        raise ValueError("当前算例版本与用于选择默认档的冻结输入不一致")
    updated = case.model_copy(update={
        "cluster_limits": limits.model_copy(update={"network_objective": DEFAULT_OBJECTIVE}),
    })
    catalog.attach_network_profiles(((entry.case_id, entry.input_sha256, updated),))
    return freeze_network(updated)[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    print(install(parser.parse_args().catalog))
