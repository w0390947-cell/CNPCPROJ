"""Conservation checks for supported relative-time interval-average forecasts."""

import pytest

from oilfield_energy.workflows.research_case.api import forecast_values, tariff_values
from oilfield_energy.workflows.research_case.contracts import CurveFile, TariffCurve


@pytest.mark.parametrize("step", [1, 5, 15, 30, 60])
def test_average_resampling_preserves_metered_energy(step):
    count = 120 // step
    raw = [100.0 + 100.0 * i for i in range(count)]
    curve = CurveFile(
        filename="power.csv",
        region="SC",
        target="bus",
        quantity="load_p",
        unit="kW",
        step_minutes=step,
        csv="minute,value\n" + "\n".join(f"{i * step},{v}" for i, v in enumerate(raw)),
    )
    effective = forecast_values(curve, 8)
    assert len(effective) == 8
    assert sum(effective) * 0.25 == pytest.approx(sum(raw) * step / 60000)
    assert effective[0] == pytest.approx(sum(raw[i // step] for i in range(15)) / 15000)


@pytest.mark.parametrize(
    "body",
    [
        "minute,value\n0,NaN",
        "minute,value\n0,inf",
        "minute,value\n0,-1",
        "wrong,value\n0,1",
        "minute,value\n0,",
    ],
)
def test_invalid_samples_preserve_source_name(body):
    c = CurveFile(
        filename="bad.csv",
        region="SC",
        target="device",
        quantity="wind_available",
        unit="MW",
        csv=body,
    )
    with pytest.raises(ValueError, match=r"bad\.csv"):
        forecast_values(c, 4)


def test_short_peak_exceeding_nameplate_is_rejected_before_averaging():
    curve = CurveFile(
        filename="pv.csv",
        region="SC",
        target="PV",
        quantity="pv_available",
        unit="kW",
        step_minutes=5,
        csv="minute,value\n0,1200\n5,0\n10,0",
    )
    assert forecast_values(curve, 1) == pytest.approx([0.4])
    with pytest.raises(ValueError, match="第 2 行.*额定容量"):
        forecast_values(curve, 1, maximum_mw=1.0)


def test_unrepresentable_sum_is_reported_as_an_import_error():
    curve = CurveFile(
        filename="load.csv", region="SC", target="bus", quantity="load_p",
        unit="MW", csv="minute,value\n0,1e308",
    )
    with pytest.raises(ValueError, match="区间平均功率"):
        forecast_values(curve, 1)


def test_tariff_samples_use_relative_quarters_and_preserve_zero():
    tariff = TariffCurve(
        filename="tariff.csv",
        csv="\ufeffminute,value\r\n0,720.25\r\n15,0\r\n30,980\r\n45,280\r\n",
    )
    assert tariff_values(tariff, 4) == (720.25, 0, 980, 280)


@pytest.mark.parametrize(
    "rows",
    [
        "0,100\n15,120\n30,140",
        "0,100\n15,120\n15,140\n45,180",
        "0,100\n15,-1\n30,140\n45,180",
        "0,100\n15,Infinity\n30,140\n45,180",
        "0,100\n15,120\n30,140\n45,180\n60,200",
    ],
)
def test_tariff_rejects_invalid_and_incomplete_intervals(rows):
    tariff = TariffCurve(filename="tariff.csv", csv="minute,value\n" + rows)
    with pytest.raises(ValueError, match=r"tariff\.csv"):
        tariff_values(tariff, 4)
