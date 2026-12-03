"""Build the local-rule cases from the six exact revisions of the Yan'an cluster."""

import argparse
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from oilfield_energy.bootstrap.adapters.research_catalog import (
    ResearchCatalog,
    freeze_network,
)
from oilfield_energy.workflows.research_case.contracts import LocalOperatingRules
from oilfield_energy.workflows.research_case.contracts_inventory import (
    SavedNetworkMember,
)


# Synthetic offsets in quarter-hours. Each station repeats two energy-balanced cycles.
STATION_OFFSETS = {
    "ess_xh": ("杏河", 0),
    "ess_px": ("盘西", 0),
    "ess_ya": ("姚山", 1),
    "ess_yq": ("杨青川", 2),
    "ess_lp": ("刘坪", 3),
    "ess_by": ("白杨", 2),
    "ess_wt": ("王台", 0),
    "ess_wy": ("武阳", 1),
}


def simulated_storage_tables(devices):
    tables, descriptions = {}, {}
    for device in devices:
        name, offset = STATION_OFFSETS[device.id]
        charge = device.power_mw * 0.20
        discharge = 2 * charge * device.eta_charge * device.eta_discharge
        day = [0.0] * 96
        windows = []
        for hour, duration, power in (
            (2, 2, -charge),
            (8, 1, discharge),
            (12, 2, -charge),
            (19, 1, discharge),
        ):
            start = 4 * hour + offset
            day[start : start + 4 * duration] = [power] * (4 * duration)
            windows.append(
                f"{hour:02}:{15 * offset:02}–{hour + duration:02}:{15 * offset:02} "
                f"{'充电' if power < 0 else '放电'} {abs(power):g} MW"
            )
        tables[device.id] = tuple(day)
        descriptions[f"{name}储能模拟日表"] = "；".join(windows) + "。其余时段待机。"
    return tables, descriptions


def install(directory: Path):
    catalog = ResearchCatalog(directory)
    entries = {e.case_id: e for e in catalog.network_entries()}
    cluster_entry = next(e for e in entries.values() if e.title == "延安区域微电网集群")
    cluster = catalog.network_revision(
        cluster_entry.case_id, cluster_entry.input_sha256
    )
    assert cluster is not None
    if len(cluster.member_cases) != 6:
        raise ValueError("延安集群应引用六个成员")

    def operating_case(source_id, source):
        case_id = uuid5(NAMESPACE_URL, "urn:oilfield:local-operation:" + source_id).hex
        if case_id in entries:
            return case_id, catalog.network_revision(
                case_id, entries[case_id].input_sha256
            )
        title = source.title + "（现行运行对照）"
        return case_id, source.model_copy(
            update={
                "title": title,
                "network": source.network.model_copy(update={"title": title}),
            }
        )

    updates, pins = [], []
    for pin in cluster.member_cases:
        case = catalog.network_revision(pin.case_id, pin.input_sha256)
        if (
            case is None
            or case.fleet_profile is None
            or catalog.network_case(pin.case_id) != case
        ):
            raise ValueError("集群成员引用与单微网正本不一致")
        reference_profile = case.fleet_profile
        case_id, case = operating_case(pin.case_id, case)
        tables, descriptions = simulated_storage_tables(case.fleet_profile.storage)
        has_svg_control = any(svg.power_factor_control is not None for svg in case.fleet_profile.svg)
        assumptions = {
            **case.fleet_profile.assumptions,
            "现行调度依据": "六区均已投用光伏三阈值限发、3/5 判定和分步恢复。以下数值与设备响应为对照实验假设。",
            "阈值定值假设": "沿用项目三阈值研究系数，最大负荷取本算例负荷曲线峰值。倒送概率用最近至多 15 个分钟观测中倒送的比例估计。",
            "触发与恢复假设": "每分钟判断一次。并网点净受电相对 15 分钟前的变化达到 10% 时紧急限发；历史不足 15 分钟时按平稳处理。平稳时最近五次中三次低于风险限值且当前仍越限才限发，限至安全阈值。高于恢复阈值、前一步出力已到位并经 3 分钟观察后，每次最多释放原限发量的 25%。",
            "风光执行假设": "风电跟随可用功率，光伏按各馈线当时可用功率比例分摊限发。对照采用采样点稳态出力，指令在当次判断生效，风光无功保持声明初值并受变流器能力约束。",
            "储能与无功假设": (
                "储能按北京时间逐日重复模拟充放电表，功率和时段均为对照实验假设，执行受设备电量上下限约束。"
                if tables
                else "本区域无储能设备。"
            )
            + ("" if has_svg_control else "SVG 保持已声明的启动无功。"),
            **descriptions,
            "计量假设": "按采样小区间起点积分。各区域分别计正向购电，倒送不计售电收益。越限保留在发生分钟。",
        }
        if has_svg_control:
            assumptions["SVG 运行方式"] = "采用独立站端功率因数控制，记录主变低压侧功率因数及补偿出力。"
        if "逐线功率因数考核" in reference_profile.assumptions:
            assumptions["逐线功率因数考核"] = reference_profile.assumptions["逐线功率因数考核"]
        if case.network.members == ["xinzhai"]:
            assumptions["renewables"] = "风电可用功率取额定容量的 25%，光伏依次取 10%、12%、14%、16%。"
            assumptions["storage"] = "三台储能按各自日表运行，初始电量取容量的 50%，下限 10%，充放电效率各 95%。期末电量由实际充放电得到。"
        rules = case.fleet_profile.local_rules or LocalOperatingRules()
        rules = rules.model_copy(
            update={
                "storage_schedule_clock": "daily_utc_plus_8" if tables else "study",
                "storage_schedule_mw": tables,
            }
        )
        study = case.fleet_profile.model_copy(update={
            "local_rules": rules,
            "assumptions": assumptions,
            "daily_power_factor_lines": reference_profile.daily_power_factor_lines,
        })
        case = case.model_copy(update={"fleet_profile": study})
        if case_id in entries:
            digest = freeze_network(case)[0]
            updates.append((case_id, entries[case_id].input_sha256, case))
        else:
            digest = catalog.create_network(case_id, case, set).input_sha256
        pins.append(SavedNetworkMember(case_id=case_id, input_sha256=digest))

    cluster_id, cluster = operating_case(cluster_entry.case_id, cluster)
    cluster = cluster.model_copy(update={"member_cases": pins})
    if cluster_id in entries:
        updates.append((cluster_id, entries[cluster_id].input_sha256, cluster))
    catalog.attach_network_profiles(tuple(updates))
    if cluster_id not in entries:
        catalog.create_network(cluster_id, cluster, set)
    updated = {e.case_id: e for e in catalog.network_entries()}
    return [*(updated[pin.case_id] for pin in pins), updated[cluster_id]]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog", type=Path, default=Path("artifacts/research-versions")
    )
    for entry in install(parser.parse_args().catalog):
        print(entry.title, entry.case_id)
