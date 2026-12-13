"""Freeze SC reference windows with measured nameplates and alternative synthetic PV locations."""

import argparse
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.project_dataset import load_dataset
from oilfield_energy.bootstrap.adapters.recipe_fleet import executable_recipe
from oilfield_energy.bootstrap.adapters.single_fleet_input import verify_fleet_profile
from oilfield_energy.field_data.xlsx_reader import read_xlsx
from oilfield_energy.workflows.research_case.contracts import ResearchCase
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase


def nameplates(path: Path) -> dict[str, Decimal]:
    sheet, = (item for item in read_xlsx(path) if item.name == "Sheet1")
    if sheet.rows[1].get("E2") != "接入光伏容量（kWP)":
        raise ValueError("unknown installed PV capacity unit")
    result = {}
    station = None
    for i, row in enumerate(sheet.rows[2:], 3):
        station = row.get(f"C{i}") or station
        if station != "山城35kV变电所":
            continue
        line, size = row.get(f"D{i}"), row.get(f"E{i}")
        if not isinstance(line, str) or line in result or not isinstance(size, (int, float)) or size <= 0:
            raise ValueError(f"invalid SC feeder in row {i}")
        result[line] = Decimal(str(size))
    if len(result) != 8:
        raise ValueError("reference workbook must contain eight SC lines")
    return result


def prepare(source: Path, bus: str, first: int, periods: int, load: float) -> NetworkResearchCase:
    sizes = nameplates(source)
    dataset, digest = load_dataset()
    spec, = (model for model in dataset.regions if model.region_id == "SC")
    recipe = ResearchCase(
        version="research-case-v1", title="山城光伏位置敏感性（参考接线）", template_sha256=digest,
        regions=(spec,), cluster_import_limit_mw=dataset.cluster_import_limit_mw,
    )
    data = executable_recipe(recipe, digest).model_dump(mode="python")
    study = data["fleet_profile"]
    identity, = data["network"]["regions"]
    if not any(node["id"] == bus and node["voltage_kv"] == 10 for node in identity["nodes"]):
        raise ValueError("scenario requires a declared 10 kV bus")
    stop = first + periods
    if not 0 <= first < stop <= spec.intervals or load <= 0:
        raise ValueError("invalid synthetic window")
    original = sum(item["capacity"] for item in identity["resources"] if item["kind"] == "pv")
    factor = tuple(
        sum(row["available_mw"][i] for row in study["pv"]) * 1000 / original
        for i in range(first, stop)
    )
    resources = [item for item in identity["resources"] if item["kind"] != "pv"]
    pv = []
    for line, size in sizes.items():
        key = "pv_sc_" + line.removeprefix("山城").removesuffix("线")
        resources.append(dict(
            id=key, name=line, node=bus, kind="pv", capacity=float(size), energy_mwh=None, source=source.name,
        ))
        # Use the very same kWp -> MW conversion as the fleet adapter.
        mw = float(size) / 1000
        pv.append(dict(id=key, bus=bus, apparent_mva=mw, available_mw=tuple(mw * f for f in factor)))
    identity["resources"] = resources
    data["network"]["sources"] = [
        *data["network"]["sources"], dict(filename=source.name, sha256=sha256(source.read_bytes()).hexdigest()),
    ]
    study["pv"] = pv
    study["start"] += timedelta(minutes=first * study["step_minutes"])
    study["purchase_price"] = study["purchase_price"][first:stop]
    for item in study["wind"]:
        item["available_mw"] = item["available_mw"][first:stop]
    for item in study["storage"]:
        item["terminal_mwh"] = item["initial_mwh"]
    study["terminal_energy_tolerance_mwh"] = 1e-6
    for field in ("p_load_mw", "q_load_mvar"):
        study[field] = [tuple(load * v for v in row) for row in study[field][first:stop]]
    study["daily_power_factor_lines"] = [
        dict(branch_id="SC_GRID_LINK", label="山城参考并网线", station_bus="SC_MAIN"),
    ]
    study["assumptions"].update({
        "光伏": f"Sheet1 八线合计 {sum(sizes.values())} kWp。假设全部接入 {bus}，沿用原合成光伏合并标幺出力，纯有功。",
        "限制": f"有功与无功负荷倍数 {load}。参考阻抗、母线、开窗库存和时序均为模拟条件，现场待核。",
    })
    case = NetworkResearchCase.model_validate(data)
    assert case.fleet_profile is not None
    verify_fleet_profile(case.fleet_profile, case.network.regions[0])
    return case


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--bus", default="SC_PV_BUS")
    parser.add_argument("--first", type=int, default=48)
    parser.add_argument("--periods", type=int, default=2)
    parser.add_argument("--load", type=float, default=1.0)
    args = parser.parse_args()
    path = Path("docs/禁止做任何改动的文档/西交大——10kV线路光伏容量统计.xlsx")
    case = prepare(path, args.bus, args.first, args.periods, args.load)
    encoded = case.model_dump_json().encode()
    NetworkResearchCase.model_validate_json(encoded)
    with args.output.open("xb") as target:
        target.write(encoded)
    print(sha256(encoded).hexdigest(), sum(nameplates(path).values()))
