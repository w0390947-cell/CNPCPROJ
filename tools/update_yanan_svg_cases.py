"""Publish SVG inventory and field-control assumptions for the Yan'an cases."""

import argparse
from pathlib import Path

from oilfield_energy.bootstrap.adapters.research_catalog import (
    ResearchCatalog,
    freeze_network,
)
from oilfield_energy.workflows.research_case.contracts_fleet import (
    ProfileSvg,
    SvgPowerFactorControl,
)
from oilfield_energy.workflows.research_case.contracts_inventory import (
    InstalledResource,
)


FIELD_CONTROL = "现行版每台 SVG 读取本站主变低压侧功率因数，目标 0.95。首个采样从启动无功开始，此后沿用上一个实际出力。低于目标时在设备容量内调节，达到或超过目标时保持出力。"
METER_ASSUMPTION = "以交流潮流计算低压端读数，并列等值主变取合计有功、无功。记录实际功率因数与出力。优化版由优化器统一分配 SVG 无功。"

# Stable branch/terminal pairs in the original saved regional topologies.
METERS = {
    "svg_xh": ("xinghe-branch-4", "xh_35", "equivalent"),
    "svg_jd": ("xinghe-branch-10", "jd_10", "transformer"),
    "svg_hs": ("xinghe-branch-11", "hs_10", "transformer"),
    "svg_xb": ("xinghe-branch-44", "xb_10_f114", "equivalent"),
    "svg_hn": ("xinghe-branch-43", "hn_10_f118", "equivalent"),
    "svg_fz": ("xinghe-branch-12", "fz_10", "transformer"),
    "svg_hz": ("huaziping-branch-8", "hz_10_i", "transformer"),
    "svg_pq": ("pingqiao-branch-6", "pq_10_i", "transformer"),
    "svg_ys": ("yushu-branch-5", "ys_10_i", "transformer"),
    "svg_px": ("shaji-branch-10", "px_10", "transformer"),
    "svg_ya": ("shaji-branch-7", "ya_10", "transformer"),
    "svg_yq": (None, None, "unavailable"),
    "svg_lp": ("shaji-branch-35", "lp_10_ii", "equivalent"),
    "svg_lp_35": ("shaji-branch-8", "lp_10", "transformer"),
    "svg_by": ("L11", "by_10", "transformer"),
    "svg_wt": ("L08", "wt_10", "transformer"),
    "svg_wy": ("L12", "wy_10", "transformer"),
}
XINGHE_LOCAL_METER_BUSES = {"svg_xb": "xb_10", "svg_hn": "hn_10"}
SAME_LEVEL_AS_STORAGE = frozenset(
    (
        "svg_xh",
        "svg_px",
        "svg_ya",
        "svg_yq",
        "svg_lp_35",
        "svg_by",
        "svg_wt",
        "svg_wy",
    )
)
LIUPING_LOW = "《西交大-资料提供.pdf》第 9 页：10 kV Ⅱ段独立间隔，6 Mvar；甲方确认与 35 kV 侧 5 Mvar SVG 为不同设备。"
LIUPING_HIGH = "客户 SVG 容量补充表刘坪行：5 Mvar；甲方确认此台与储能同接入电压等级，储能统计表列 35 kV。"


def svg_inventory(resource):
    if resource.id == "svg_lp":
        return resource.model_copy(
            update={
                "name": "刘坪 10 kV SVG",
                "capacity": 6.0,
                "source": LIUPING_LOW,
            }
        )
    if resource.id in SAME_LEVEL_AS_STORAGE:
        return resource.model_copy(
            update={
                "source": LIUPING_HIGH
                if resource.id == "svg_lp_35"
                else "容量采用客户 SVG 补充表。甲方确认 SVG 与本站储能同接入电压等级，采用储能统计表对应电压；母线段、间隔待确认。",
            }
        )
    return resource.model_copy(
        update={
            "source": "按项目确认的两图对照口径，接入电压取 11 月 25 日图的本站电压等级，SVG 容量取 11 月 30 日图的本站 SVG 栏。图中未列具体母线段和间隔。",
        }
    )


def updated_member(case):
    region = case.network.regions[0]
    profile = case.fleet_profile
    if profile is None:
        raise ValueError(f"{case.title} 缺少可运行输入")

    resources = [r if r.kind != "svg" else svg_inventory(r) for r in region.resources]
    svgs = list(profile.svg)
    if region.id == "shaji" and all(r.id != "svg_lp_35" for r in resources):
        resources.append(
            InstalledResource(
                id="svg_lp_35",
                name="刘坪 35 kV SVG",
                node="lp_35",
                kind="svg",
                capacity=5.0,
                energy_mwh=None,
                source=LIUPING_HIGH,
            )
        )
        svgs.append(
            ProfileSvg(
                id="svg_lp_35",
                bus="lp_35",
                s_mva=5,
                low_mvar=-5,
                high_mvar=5,
                startup_mvar=0,
            )
        )

    assumptions = dict(profile.assumptions)
    assumptions["SVG 容量与启动"] = "SVG 按 ±额定容量建模，启动无功取 0 Mvar。" + (
        "刘坪两台分别为 10 kV Ⅱ段 6 Mvar 和 35 kV 侧 5 Mvar。"
        if region.id == "shaji"
        else ""
    )
    assumptions["SVG 接线"] = (
        "补充表内 16 台 SVG 按站名对应：接入电压取 11 月 25 日图，额定无功容量取 11 月 30 日图。"
        "刘坪另有 PDF 单列的 10 kV Ⅱ段 6 Mvar SVG。两图未列功率因数量测回路。"
    )
    assumptions["SVG 现场控制"] = FIELD_CONTROL + METER_ASSUMPTION
    if profile.local_rules is not None:
        previous = assumptions.get("储能与无功假设", "")
        if "SVG 保持已声明的启动无功。" in previous:
            assumptions["储能与无功假设"] = previous.replace(
                "SVG 保持已声明的启动无功。", ""
            )
        previous = assumptions.get("风光执行假设", "")
        assumptions["风光执行假设"] = previous.replace(
            "设备无功保持声明初值", "风光无功保持声明初值"
        )
        assumptions["SVG 运行方式"] = (
            "采用独立站端功率因数控制，记录主变低压侧功率因数及补偿出力。"
        )
    else:
        assumptions["SVG 运行方式"] = (
            "优化算例中的 SVG 出力由优化算法分配，现场控制资料用于对照。"
        )
        if region.id == "xinzhai":
            assumptions["renewables"] = "风电可用功率取额定容量的 25%，光伏依次取 10%、12%、14%、16%。"
            assumptions["storage"] = "三台储能分别调度，初始电量取容量的 50%，下限 10%，充放电效率各 95%。"

    updated_svgs = []
    station_meters = {
        (branch["from_bus_id"], branch["to_bus_id"]): branch["branch_id"]
        for branch in profile.network["branches"]
        if branch["kind"] == "transformer"
    }
    for svg in svgs:
        if svg.id == "svg_lp":
            svg = svg.model_copy(
                update={"s_mva": 6.0, "low_mvar": -6.0, "high_mvar": 6.0}
            )
        branch, bus, source = METERS[svg.id]
        low_bus = XINGHE_LOCAL_METER_BUSES.get(svg.id)
        if low_bus is not None:
            local_branch = station_meters.get((svg.bus, low_bus))
            if local_branch is not None:
                branch, bus, source = local_branch, low_bus, "equivalent"
        updated_svgs.append(
            svg.model_copy(
                update={
                    "power_factor_control": SvgPowerFactorControl(
                        target=0.95, branch_id=branch, bus_id=bus, meter_source=source
                    ),
                }
            )
        )
    new_profile = type(profile).model_validate(
        {
            **profile.model_dump(),
            "svg": updated_svgs,
            "assumptions": assumptions,
        }
    )
    return case.model_copy(
        update={
            "network": case.network.model_copy(
                update={"regions": [region.model_copy(update={"resources": resources})]}
            ),
            "fleet_profile": new_profile,
        }
    )


def publish(directory: Path):
    catalog = ResearchCatalog(directory)
    titles = {"延安区域微电网集群", "延安区域微电网集群（现行运行对照）"}
    clusters = [entry for entry in catalog.network_entries() if entry.title in titles]
    if len(clusters) != len(titles):
        raise ValueError("找不到延安原集群和现行运行对照集群")
    updates = []
    for entry in clusters:
        cluster = catalog.network_revision(entry.case_id, entry.input_sha256)
        if cluster is None or len(cluster.member_cases) != 6:
            raise ValueError(f"{entry.title} 缺少六区成员引用")
        regions, pins = [], []
        for pin, region in zip(
            cluster.member_cases, cluster.network.regions, strict=True
        ):
            original = catalog.network_revision(pin.case_id, pin.input_sha256)
            if original is None or original.network.regions != [region]:
                raise ValueError(f"{entry.title} 成员拓扑与引用版本不一致")
            member = updated_member(original)
            regions.append(member.network.regions[0])
            pins.append(
                pin.model_copy(update={"input_sha256": freeze_network(member)[0]})
            )
            updates.append((pin.case_id, pin.input_sha256, member))
        updates.append(
            (
                entry.case_id,
                entry.input_sha256,
                cluster.model_copy(
                    update={
                        "network": cluster.network.model_copy(
                            update={"regions": regions}
                        ),
                        "member_cases": pins,
                    }
                ),
            )
        )
    catalog.attach_network_profiles(tuple(updates))
    return [case.title for _, _, case in updates]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog", type=Path, default=Path("artifacts/research-versions")
    )
    for title in publish(parser.parse_args().catalog):
        print(title)
