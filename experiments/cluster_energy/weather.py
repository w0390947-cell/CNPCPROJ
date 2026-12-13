"""Make whole-day 15-minute scenario forecasts from the project's four archived POWER windows."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from hashlib import sha256
import csv
import json
import sys


def make(path, date):
    import numpy as np
    import pvlib
    import windpowerlib
    from windpowerlib.power_output import power_curve

    data = json.loads(path.read_bytes())
    first = datetime.strptime(date, "%Y%m%d").replace(
        tzinfo=timezone(timedelta(hours=8))
    )
    if data["header"]["time_standard"] != "UTC" or data["geometry"]["coordinates"][
        :2
    ] != [109.5, 36.6]:
        raise ValueError("weather source mismatch")
    utc = first.astimezone(timezone.utc)

    def series(key, unit):
        if data["parameters"][key]["units"] != unit:
            raise ValueError("unexpected units")
        raw = data["properties"]["parameter"][key]
        hours = np.arange(-1, 25)
        values = np.array(
            [raw[(utc + timedelta(hours=int(i))).strftime("%Y%m%d%H")] for i in hours]
        )
        if not np.all(np.isfinite(values)) or np.any(
            values == data["header"]["fill_value"]
        ):
            raise ValueError("missing hourly weather")
        return np.interp(np.arange(96) / 4, hours + 0.5, values)

    ghi = series("ALLSKY_SFC_SW_DWN", "Wh/m^2")
    speed = series("WS50M", "m/s")
    temp = series("T2M", "C")
    if min(ghi.min(), speed.min()) < 0:
        raise ValueError("invalid weather")
    ref = Path(windpowerlib.__file__).parent / "oedb" / "power_curves.csv"
    with ref.open(encoding="utf8") as f:
        curve = next(
            row for row in csv.DictReader(f) if row["turbine_type"] == "AD116/5000"
        )
    curve.pop("turbine_type")
    knots = sorted((float(k), float(v)) for k, v in curve.items() if v)
    wind = (
        power_curve(
            speed * (90 / 50) ** 0.14, *map(np.asarray, zip(*knots, strict=True))
        )
        / 5e6
    )
    module = pvlib.temperature.faiman(ghi, temp, speed * (10 / 50) ** 0.14)
    pv = 0.96 * pvlib.pvsystem.pvwatts_dc(ghi, module, 1.0, -0.004)
    return dict(
        start=first.isoformat(),
        wind=np.clip(wind, 0, 1).tolist(),
        pv=np.clip(pv, 0, 1).tolist(),
        sha256=sha256(path.read_bytes()).hexdigest(),
        curve_sha256=sha256(ref.read_bytes()).hexdigest(),
        source=str(path),
        pvlib=pvlib.__version__,
        windpowerlib=windpowerlib.__version__,
    )


if __name__ == "__main__":
    sys.path.insert(0, "tmp/optimization-goal/weather-v43")
    root = Path("artifacts/optimization-goal-20261212")
    days = {
        d[:-2] + suffix: make(root / f"power-yanan-{d}.json", d[:-2] + suffix)
        for suffix in ("15", "16")
        for d in ("20240115", "20240415", "20240715", "20241015")
    }
    for d, w in days.items():
        print(d, [(k, max(w[k]), sum(w[k]) / 96) for k in ("wind", "pv")])
    Path(__file__).with_name("weather.json").write_text(
        json.dumps(days, indent=2, allow_nan=False), encoding="utf8"
    )
