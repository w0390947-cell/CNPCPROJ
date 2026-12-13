"""Integrity tests for the paired, weather-driven study. Generate its artifacts first."""

from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pytest

from .baseline import HERE, PIN
from .bounds import checked
from .seasons import WEATHER, folder


def read(name):
    return json.loads((HERE / name).read_bytes())


@pytest.mark.parametrize("day", list(WEATHER))
def test_weather_inputs(day):
    w = WEATHER[day]
    assert w["start"].replace("-", "")[:8] == day
    assert sha256(Path(w["source"]).read_bytes()).hexdigest() == w["sha256"]
    for k in ("wind", "pv"):
        assert len(w[k]) == 96 and 0 <= min(w[k]) <= max(w[k]) <= 1


@pytest.mark.parametrize("day,step", [(d, 10) for d in WEATHER] + [("20240715", 1)])
def test_weather_pair(day, step):
    base = read(f"season-{day}-{step}s.json")
    trial = read(f"paired-{day}-{step}s.json")
    assert base["weather_sha256"] == WEATHER[day]["sha256"] and base["parent"] == PIN
    assert len(base["regions"]) == len(trial["regions"]) == 6
    assert base["baseline_mwh"] == trial["baseline_mwh"]
    assert base["floor_mwh"] == pytest.approx(
        sum(r["floor_mwh"] for r in base["regions"])
    )
    assert base["upper_pct"] == pytest.approx(
        100 * (1 - base["floor_mwh"] / base["baseline_mwh"])
    )
    if day.endswith("16"):
        assert trial["bill_ratio"] == 1.15
    for r, t in zip(base["regions"], trial["regions"], strict=True):
        assert r["name"] == t["name"]
        data = checked(folder(day, step), r)
        assert data["pq"].shape == (86400 // step, 2)
        if "failure" in t:
            assert "candidate_mwh" not in trial and "reduction_pct" not in trial
            continue
        x = t["trial"]
        assert x["original_mwh"] == pytest.approx(r["purchased_mwh"])
        assert x["original_cost"] == pytest.approx(r["cost_cny"])
        assert x["candidate_mwh"] + 1e-7 >= r["floor_mwh"]
    if "candidate_mwh" in trial:
        assert trial["candidate_mwh"] == pytest.approx(
            sum(t["trial"]["candidate_mwh"] for t in trial["regions"])
        )
        assert trial["reduction_pct"] <= trial["upper_pct"] + 1e-7


def test_identical_weather_at_coincident_seconds():
    day = "20240715"
    for r in read(f"season-{day}-10s.json")["regions"]:
        name = r["name"]
        with (
            np.load(folder(day, 1) / (name + ".npz")) as fine,
            np.load(folder(day, 10) / (name + ".npz")) as coarse,
        ):
            for k in ("load", "q", "available"):
                np.testing.assert_array_equal(fine[k][::10], coarse[k])


def test_feeder_conditions():
    data = read("edge.json")
    w = data["winter"]
    assert w["missing_mwh"] == pytest.approx(
        w["minimum_import_mwh"] - w["rating_mva"] * w["seconds"] / 3600
    )
    assert w["missing_mwh"] > 16 and w["violating_instants_even_at_max_discharge"] > 0
    a = data["autumn"]
    assert a["required_mw"] > a["rating_mva"]
    s = data["spring"]
    assert s["seeded_lower_mw"] < s["rating_mva"] < s["stress_lower_mw"]


def test_bill_tradeoff():
    plain = read("paired-20240715-1s.json")
    assert plain["baseline_cost"] < plain["candidate_cost"]
    for ratio in ("1.0", "1.15"):
        output = read(f"bill-20240715-1s-{ratio}.json")
        summary = output["summary"]
        assert summary["original_cost"] == pytest.approx(plain["baseline_cost"])
        assert summary["original_mwh"] == pytest.approx(plain["baseline_mwh"])
        assert summary["saved_cny"] > 0
        assert 0 < summary["reduction_pct"] < plain["reduction_pct"]
        if ratio == "1.15":
            for row in output["regions"]:
                assert row["candidate_mwh"] < row["original_mwh"]
                assert row["candidate_cost"] < row["original_cost"]
                assert (
                    row["checks"]["thermal_fail"] == row["checks"]["voltage_fail"] == 0
                )
            assert (
                output["regions"][0]["checks"]["stations"]["xinghe-branch-3"][
                    "export_samples"
                ]
                == 86400
            )
            assert output["regions"][1]["checks"]["pf_fail"] == 62
