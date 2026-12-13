"""Generate short, synthetic supply/demand steps from a frozen single-grid opening."""

import argparse
from hashlib import sha256
from pathlib import Path

from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase


def stress(raw: bytes, periods: int, load: float, wind: float) -> NetworkResearchCase:
    case = NetworkResearchCase.model_validate_json(raw)
    study = case.fleet_profile
    if (
        study is None or len(case.network.regions) != 1 or not 2 <= periods <= study.periods
        or case.device_command_events or case.execution_events or study.curve_interpolation != "hold"
        or not 0 < load <= 2 or not 0 <= wind <= 1
    ):
        raise ValueError("requires an unmodified held single-grid opening and finite scaling factors")
    events = {row.device_id: row for row in case.storage_energy_events}
    if (
        len(events) != len(case.storage_energy_events)
        or set(events) != {storage.id for storage in study.storage}
        or any(row.deadline_minute != study.periods * study.step_minutes
               or row.tolerance_mwh != study.terminal_energy_tolerance_mwh for row in events.values())
    ):
        raise ValueError("can only map a single original end target per storage with identical tolerance")
    data = case.model_dump()
    profile = data["fleet_profile"]
    for field in ("p_load_mw", "q_load_mvar"):
        profile[field] = tuple(
            row if i == 0 else tuple(load * v for v in row)
            for i, row in enumerate(profile[field][:periods])
        )
    for kind in ("wind", "pv"):
        for device in profile[kind]:
            device["available_mw"] = tuple(
                value * wind if i and kind == "wind" else value
                for i, value in enumerate(device["available_mw"][:periods])
            )
    for storage in profile["storage"]:
        storage["terminal_mwh"] = events[storage["id"]].target_mwh
    profile["purchase_price"] = profile["purchase_price"][:periods]
    profile["assumptions"]["合成压力试验"] = (
        f"起点和首时段不变，后续 P、Q 乘 {load}，风电可用量乘 {wind}。"
        f"原末态任务按相同库存及容差迁至试验末端。输入 SHA-256 {sha256(raw).hexdigest()}。"
    )
    data["storage_energy_events"] = []
    data["title"] = f"{case.network.regions[0].id} 短窗合成阶跃"
    return NetworkResearchCase.model_validate(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--load", type=float, required=True)
    parser.add_argument("--wind", type=float, required=True)
    parser.add_argument("--periods", type=int, default=2)
    args = parser.parse_args()
    case = stress(args.source.read_bytes(), args.periods, args.load, args.wind)
    raw = case.model_dump_json().encode()
    NetworkResearchCase.model_validate_json(raw)
    with args.output.open("xb") as stream:
        stream.write(raw)
    print(sha256(raw).hexdigest())
