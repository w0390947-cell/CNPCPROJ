"""Generate isolated weather-driven held windows from NASA POWER hourly data."""

import argparse
import csv
import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import isfinite
from pathlib import Path


def weather_factors(weather, opening):
    import numpy as np
    import pvlib
    import windpowerlib
    from windpowerlib.power_output import power_curve

    if weather["header"]["time_standard"] != "UTC" or opening.utcoffset() is None:
        raise ValueError("requires UTC source and timezone-aware local opening")
    source = weather["properties"]["parameter"]
    utc = opening.astimezone(timezone.utc)
    if utc.minute or utc.second or utc.microsecond:
        raise ValueError("requires a full hour as the opening")

    def series(key, unit):
        if weather["parameters"][key]["units"] != unit:
            raise ValueError("unexpected weather unit")
        samples = [source[key][(utc + timedelta(hours=i)).strftime("%Y%m%d%H")] for i in (-1, 0)]
        if any(not isfinite(x) or x == weather["header"]["fill_value"] for x in samples):
            raise ValueError("missing hourly measurement")
        # Treat hourly averages as centred in their hour for this synthetic
        # profile, and interpolate to the two 15-minute interval midpoints.
        return np.interp([.125, .375], [-.5, .5], samples)

    irradiance = series("ALLSKY_SFC_SW_DWN", "Wh/m^2")
    speed = series("WS50M", "m/s")
    temperature = series("T2M", "C")
    if np.any(irradiance < 0) or np.any(speed < 0):
        raise ValueError("invalid speed or solar energy")
    path = Path(windpowerlib.__file__).parent / "oedb" / "power_curves.csv"
    with path.open(encoding="utf8") as f:
        curve = next(row for row in csv.DictReader(f) if row["turbine_type"] == "AD116/5000")
    curve.pop("turbine_type")
    knots = sorted((float(k), float(v)) for k, v in curve.items() if v)
    wind = power_curve(speed * (90/50)**.14, *map(np.asarray, zip(*knots, strict=True))) / 5e6
    module = pvlib.temperature.faiman(irradiance, temperature, speed * (10/50)**.14)
    solar = .96 * pvlib.pvsystem.pvwatts_dc(irradiance, module, 1., -.004)
    return dict(wind=np.clip(wind, 0, 1).tolist(), pv=np.clip(solar, 0, 1).tolist(),
                windpowerlib=windpowerlib.__version__, pvlib=pvlib.__version__,
                reference_curve_sha256=sha256(path.read_bytes()).hexdigest(),
                ghi=irradiance.tolist(), ws50m=speed.tolist(), temperature_c=temperature.tolist())


def build(source, weather, opening, load_scale, *, return_initial=False):
    from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase

    case = NetworkResearchCase.model_validate_json(source)
    if (len(case.network.regions) != 1 or case.execution_events or case.device_command_events
            or case.fleet_profile is None or not 0 < load_scale <= 2):
        raise ValueError("expected one unmodified single region")
    study = case.fleet_profile
    if (study.step_minutes != 15 or study.periods != 96 or study.curve_interpolation != "hold"
            or study.start.hour or study.start.minute or opening.utcoffset() != timedelta(hours=8)
            or opening.hour == 23):
        raise ValueError("requires a full held day and a local +08:00 opening")
    factors = weather_factors(json.loads(weather), opening)
    data = case.model_dump()
    profile = data["fleet_profile"]
    start = 4 * opening.hour
    profile["start"] = opening
    for field in ("p_load_mw", "q_load_mvar"):
        profile[field] = tuple(tuple(x * load_scale for x in row) for row in profile[field][start:start+2])
    profile["purchase_price"] = profile["purchase_price"][start:start+2]
    capacity = {(r["kind"], r["id"]): r["capacity"] for r in data["network"]["regions"][0]["resources"]}
    for kind in ("wind", "pv"):
        for device in profile[kind]:
            rated = capacity[kind, device["id"]] / (1000 if kind == "pv" else 1)
            if max(device["available_mw"]) > rated + 1e-6:
                raise ValueError("inconsistent installed capacity units")
            available = tuple(float(rated * x) for x in factors[kind])
            device["available_mw"] = available
            device["initial_p"] = {"value": .5 * available[0], "source": "specified"}
            device["initial_q"] = {"value": 0., "source": "specified"}
    events = {row.device_id: row for row in case.storage_energy_events}
    if return_initial and (events or not study.storage or any(s.terminal_mwh is not None for s in study.storage)):
        raise ValueError("inventory return can only be added to untargeted storage")
    if not return_initial and (
        len(events) != len(case.storage_energy_events) or set(events) != {s.id for s in study.storage}
    ):
        raise ValueError("requires a single terminal event per storage")
    for device in profile["storage"]:
        if return_initial:
            device["terminal_mwh"] = device["initial_mwh"]
            continue
        event = events[device["id"]]
        if event.deadline_minute != 1440 or event.tolerance_mwh != study.terminal_energy_tolerance_mwh:
            raise ValueError("different inventory deadline or tolerance")
        device["terminal_mwh"] = event.target_mwh
    data["storage_energy_events"] = []
    data["title"] = f"{case.network.regions[0].id} 季节气象压力试验"
    profile["assumptions"]["季节试验覆盖原时序假设"] = (
        f"NASA POWER 小时再分析及卫星格点，50 m 风速按 0.14 幂律换算至 90 m，"
        f"AD116/5000 归一化参考曲线，水平面 Faiman 与 PVWatts 及 96% 变流效率。"
        f"原同钟点负荷乘 {load_scale}，新能源初始取首段可用量一半、无功为零。"
        + ("合成期末回到逐台原始库存。" if return_initial else "沿用原储能初值和终值任务。")
        + "独立半小时试验，不代表现场量测。"
    )
    validated = NetworkResearchCase.model_validate(data)
    return validated.model_dump_json().encode(), dict(
        scope="synthetic_independent_half_hour", local_time=opening.isoformat(),
        weather_source="NASA POWER", coordinates=json.loads(weather)["geometry"]["coordinates"],
        source_sha256=sha256(source).hexdigest(), weather_sha256=sha256(weather).hexdigest(),
        load_scale=load_scale, return_initial=return_initial, factors=factors,
        script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=Path)
    parser.add_argument("weather", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--opening", type=datetime.fromisoformat, required=True)
    parser.add_argument("--load-scale", type=float, required=True)
    parser.add_argument("--return-initial", action="store_true")
    args = parser.parse_args()
    raw, manifest = build(args.case.read_bytes(), args.weather.read_bytes(), args.opening, args.load_scale,
                          return_initial=args.return_initial)
    with args.output.open("xb") as stream:
        stream.write(raw)
    with args.output.with_suffix(".manifest.json").open("x", encoding="utf8") as stream:
        json.dump(dict(**manifest, case_sha256=sha256(raw).hexdigest()), stream, indent=2, allow_nan=False)
