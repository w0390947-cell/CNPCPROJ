"""Install a verified local network pack via the regular research case save API."""

import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import NAMESPACE_URL, uuid5

from oilfield_energy.bootstrap.adapters.inventory_fleet import (
    InventoryBaseline,
    prepare_inventory_baseline,
)
from oilfield_energy.bootstrap.adapters.research_catalog import (
    ResearchCatalog,
    freeze_network,
)
from oilfield_energy.bootstrap.adapters.research_hour import verify_hour_inventory
from oilfield_energy.bootstrap.adapters.single_fleet_input import (
    fleet_from_hour,
    prepare_interval_profile,
)
from oilfield_energy.workflows.research_case.contracts_fleet import FleetClusterLimits
from oilfield_energy.workflows.research_case.contracts_hour import (
    HourStudyInput,
    HourStudyResult,
)
from oilfield_energy.workflows.research_case.contracts_inventory import (
    NetworkCaseEntry,
    NetworkInventory,
    NetworkResearchCase,
    SavedNetworkMember,
)


INDEPENDENT_SUPPLY_SOURCE = "各成员通过各自的并网点独立受电。仿真不通过跨区联络线送电。总受电上限取成员上限之和。"


def install(
    pack: NetworkInventory,
    port: int,
    *,
    baseline: InventoryBaseline,
) -> list[NetworkCaseEntry]:
    derived = [prepare_inventory_baseline(region, baseline) for region in pack.regions]
    for region, profile in derived:
        prepare_interval_profile(profile, region)
    profiles = {region.id: profile for region, profile in derived}
    pack = pack.model_copy(update={"regions": [region for region, _ in derived]})

    def save(
        network: NetworkInventory, members: list[SavedNetworkMember]
    ) -> NetworkCaseEntry:
        case = NetworkResearchCase(
            version="research-network-v1",
            title=network.title,
            network=network,
            member_cases=members,
            fleet_profile=profiles[network.members[0]]
            if len(network.members) == 1
            else None,
            cluster_limits=FleetClusterLimits(
                import_limit_mw=sum(
                    profiles[name].pcc_max_mw for name in network.members
                ),
                min_power_factor=0.95,
                source=INDEPENDENT_SUPPLY_SOURCE,
            )
            if len(network.members) > 1
            else None,
        )
        raw = json.dumps(
            case.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        key = uuid5(
            NAMESPACE_URL, "urn:oilfield:research-case:" + sha256(raw).hexdigest()
        ).hex
        url = f"http://127.0.0.1:{port}/api/research/cases/{key}"
        request = Request(url, raw, {"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=45) as response:
            entry = NetworkCaseEntry.model_validate_json(response.read())
        if entry.case_id != key:
            raise ValueError("保存后返回的算例编号与请求不符")
        return entry

    if len(pack.regions) == 1:
        return [save(pack, [])]
    entries = []
    for region in pack.regions:
        single = NetworkInventory(
            version=pack.version,
            title=region.title,
            regions=[region],
            members=[region.id],
            sources=pack.sources,
            ties=[],
        )
        entries.append(save(single, []))
    members = [
        SavedNetworkMember(case_id=row.case_id, input_sha256=row.input_sha256)
        for row in entries
    ]
    return [*entries, save(pack, members)]


def upgrade_saved(directory: Path, baseline: InventoryBaseline) -> list[str]:
    catalog = ResearchCatalog(directory)
    updates = []
    members = {}
    for entry in sorted(catalog.network_entries(), key=lambda item: len(item.regions)):
        case = catalog.network_case(entry.case_id)
        if case is None:
            raise ValueError("迁移期间算例已消失")
        if len(entry.regions) == 1:
            current = directory / "hourly" / entry.case_id / "current.json"
            if case.fleet_profile is not None:
                modeled = case
            elif current.is_file():
                report = HourStudyResult.model_validate_json(current.read_bytes())
                raw = (
                    current.parent / report.study_input_sha256 / "inputs.json"
                ).read_bytes()
                if (
                    not report.passed
                    or report.case_id != entry.case_id
                    or report.source_input_sha256 != entry.input_sha256
                    or sha256(raw).hexdigest() != report.study_input_sha256
                ):
                    raise ValueError("已保存的验证输入与原算例不一致")
                hour = HourStudyInput.model_validate_json(raw)
                verify_hour_inventory(hour, case)
                profile = fleet_from_hour(hour)
                modeled = case.model_copy(update={"fleet_profile": profile})
            else:
                region, profile = prepare_inventory_baseline(
                    case.network.regions[0], baseline
                )
                modeled = case.model_copy(
                    update={
                        "network": case.network.model_copy(
                            update={"regions": [region]}
                        ),
                        "fleet_profile": profile,
                    }
                )
            assert modeled.fleet_profile is not None
            prepare_interval_profile(modeled.fleet_profile, modeled.network.regions[0])
            members[entry.case_id] = modeled
        elif case.cluster_limits is not None:
            modeled = case
        else:
            selected = tuple(members[pin.case_id] for pin in case.member_cases)
            studies = tuple(member.fleet_profile for member in selected)
            if None in studies:
                raise ValueError("集群成员须有已校验的仿真输入")
            axes = {
                (study.start.isoformat(), study.periods, study.step_minutes)
                for study in studies
                if study is not None
            }
            if len(axes) != 1:
                raise ValueError(
                    "集群时域须匹配已有成员。请选择与已保存研究输入一致的仿真起点"
                )
            modeled = case.model_copy(
                update={
                    "network": case.network.model_copy(
                        update={"regions": [m.network.regions[0] for m in selected]}
                    ),
                    "member_cases": [
                        SavedNetworkMember(
                            case_id=pin.case_id, input_sha256=freeze_network(member)[0]
                        )
                        for pin, member in zip(case.member_cases, selected, strict=True)
                    ],
                    "cluster_limits": FleetClusterLimits(
                        import_limit_mw=sum(
                            study.pcc_max_mw for study in studies if study is not None
                        ),
                        min_power_factor=0.95,
                        source=INDEPENDENT_SUPPLY_SOURCE,
                    ),
                }
            )
        if modeled != case:
            updates.append((entry.case_id, entry.input_sha256, modeled))
    if updates:
        catalog.attach_network_profiles(tuple(updates))
    return [case.title for _, _, case in updates]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pack", type=Path, nargs="?")
    parser.add_argument("--upgrade-catalog", type=Path)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--baseline-start",
        type=datetime.fromisoformat,
        required=True,
        help="必填。带时区的仿真起点，用于生成可执行的研究输入。",
    )
    args = parser.parse_args()
    if args.baseline_start.utcoffset() is None:
        parser.error("--baseline-start 需要时区")
    baseline = InventoryBaseline(args.baseline_start)
    if args.upgrade_catalog is not None:
        if args.pack is not None:
            parser.error("目录升级只接受一个目录来源")
        for title in upgrade_saved(args.upgrade_catalog, baseline):
            print(title)
        return
    if args.pack is None:
        parser.error("需要一个资料包路径或 --upgrade-catalog")
    if args.pack.stat().st_size > 8 * 1024 * 1024:
        parser.error("网络资料包超过 8 MiB")
    for entry in install(
        NetworkInventory.model_validate_json(args.pack.read_bytes()),
        args.port,
        baseline=baseline,
    ):
        print(entry.title, entry.case_id)


if __name__ == "__main__":
    main()
