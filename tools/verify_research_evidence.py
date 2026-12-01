"""Independently check a research workspace JSON export using the Python standard library."""

import argparse
import csv
import hashlib
import io
import json
from datetime import datetime
from math import fsum, isclose, isfinite
from pathlib import Path


def expected_profile(
    curve: dict, area: dict, events: list[dict]
) -> tuple[str, list[float]]:
    """Independently integrate source intervals and apply frozen clock events."""
    kind, target = curve["quantity"], curve["target"]
    capacity = None
    if kind in ("wind_available", "pv_available"):
        device = next(d for d in area["resources"] if d["resource_id"] == target)
        target, capacity = device["bus_id"], device["p_max_mw"]
    scale = 1000 if curve["unit"] in ("kW", "kvar") else 1
    rows = csv.DictReader(io.StringIO(curve["csv"].lstrip("\ufeff")))
    dt, step = area["interval_minutes"], curve["step_minutes"]
    duration = area["intervals"] * dt
    if dt != 15 or step not in (1, 5, 15, 30, 60) or not 0 < duration <= 1440:
        raise ValueError(f"{curve['filename']}: 时域或采样步长超出支持范围")
    minutes = []
    for row in rows:
        if int(row["minute"]) != len(minutes) or len(minutes) + step > duration:
            raise ValueError(f"{curve['filename']}: 区间起点不连续")
        value = float(row["value"]) / scale
        if not isfinite(value):
            raise ValueError(f"{curve['filename']}: 区间功率无效")
        minutes.extend([value] * step)
    if len(minutes) != duration:
        raise ValueError(f"{curve['filename']}: 曲线时域不匹配")
    averages = [fsum(minutes[t : t + dt]) / dt for t in range(0, len(minutes), dt)]
    start = datetime.fromisoformat(area["start"])
    affects = {
        "load_p": ("load_surge", "load_drop"),
        "load_q": ("load_surge", "load_drop"),
        "wind_available": ("wind_surge",),
        "pv_available": ("pv_surge",),
    }
    for event in events:
        if (
            event["target"] != area["region_id"]
            or event["event_type"] not in affects[kind]
        ):
            continue
        for i, value in enumerate(averages):
            minute = start.hour * 60 + start.minute + i * dt
            if event["start"] <= minute < event["end"]:
                adjusted = value * event["magnitude"]
                averages[i] = adjusted if capacity is None else min(adjusted, capacity)
    return target, averages


def verify(document: dict) -> dict:
    saved, status = document["input"], document["status"]
    result = document.get("result")
    if status["name"] != saved["request"]["name"] or (
        (status["state"] == "succeeded") != (result is not None)
    ):
        raise ValueError("运行身份或完成状态与证据不符")
    if result and (
        saved["revision"] != result["metadata"]["dataset_sha256"]
        or saved["request"] != result["request"]
    ):
        raise ValueError("运行结果与冻结算例或求解配置不符")
    case = saved["case"]
    source = saved.get("case_source_json")
    if source is not None:
        canonical = json.loads(source)
        if not case.get("members"):
            canonical.setdefault("members", [])
            case = {"members": [], **case}
        if not case.get("disabled_resources"):
            canonical.setdefault("disabled_resources", [])
            case = {"disabled_resources": [], **case}
        if (
            hashlib.sha256(source.encode("utf-8")).hexdigest() != saved["revision"]
            or canonical != case
        ):
            raise ValueError("算例内容与冻结的版本原文或 SHA-256 不一致")
    single = (result or {}).get("single_execution")
    forecast = (single or {}).get("input_forecast")
    areas = {r["region_id"]: r for r in case["regions"]}
    checked = []
    for curve, digest in zip(
        case.get("curves", ()), saved["curve_sha256"], strict=True
    ):
        raw = curve["csv"]
        if hashlib.sha256(raw.encode("utf-8")).hexdigest() != digest:
            raise ValueError(f"{curve['filename']}: 原始 CSV 的 SHA-256 不一致")
        row = {
            "filename": curve["filename"],
            "target": curve["target"],
            "sha256": digest,
        }
        if forecast and curve["region"] == single["region"]:
            kind = curve["quantity"]
            target, expected = expected_profile(
                curve, areas[curve["region"]], saved["request"]["events"]
            )
            values = next(x["values"] for x in forecast[kind] if x["bus_id"] == target)
            if not all(
                isclose(a, b, rel_tol=1e-9, abs_tol=1e-10)
                for a, b in zip(expected, values, strict=True)
            ):
                raise ValueError(f"{curve['filename']}: 时段预测与冻结曲线和事件不一致")
            recorded = fsum(values) * forecast["step_minutes"] / 60
            row.update(energy=recorded, unit="Mvarh" if kind == "load_q" else "MWh")
        checked.append(row)
    summary = {
        "run": status["simulation_id"],
        "state": status["state"],
        "canonical_source_verified": source is not None,
        "curves": checked,
    }
    if single and len(result["timeseries"]) == saved["request"]["steps"]:
        minutes = areas[single["region"]]["interval_minutes"]
        loss = fsum(x["active_loss_mw"] for x in result["timeseries"]) * minutes / 60
        if not isclose(
            loss, result["executive_summary"]["total_active_loss_mwh"], abs_tol=1e-9
        ):
            raise ValueError("单区域规划网损复算与报告不一致")
        summary["planning_loss_mwh"] = loss
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="研发工作区导出的 JSON 证据包")
    args = parser.parse_args()
    try:
        report = verify(json.loads(args.evidence.read_bytes()))
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        StopIteration,
    ) as exc:
        parser.exit(1, f"证据复核失败：{exc}\n")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
