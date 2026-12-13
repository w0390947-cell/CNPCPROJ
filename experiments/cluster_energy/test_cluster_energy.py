import itertools
import json

import numpy as np
import pytest

from .baseline import OUT, HERE, setup, catalog
from .cuts import cuts
from .trial import terminal_bill
from .feedback import clock, released_limit
from .schedule import shape


def test_cut_against_all_disjoint_intervals():
    for signal in itertools.product([-1, 0, 1], repeat=5):
        net = np.array(signal)
        intervals = cuts(net, 0.6)
        best = sum(sum(net[a:b]) - 0.6 for a, b in intervals)
        assert all(0 <= a < b <= len(net) for a, b in intervals)
        assert all(a[1] <= b[0] for a, b in zip(intervals, intervals[1:]))
        expected = max(
            sum(net * np.array(mask))
            - 0.6 * sum(v and (i == 0 or not mask[i - 1]) for i, v in enumerate(mask))
            for mask in itertools.product([0, 1], repeat=5)
        )
        assert best == pytest.approx(expected)


def test_meter_no_offset():
    r = terminal_bill([np.array([1 + 1j, -0.5 - 1j])], 1.0)
    assert (r["in_mwh"], r["out_mwh"], r["q_abs_mvarh"]) == (1, 0.5, 2)
    assert terminal_bill([], 1.0) == dict(state="open")


def test_measurement_release():
    nominal = np.ones((61, 2))
    data = np.column_stack([np.linspace(0.99, 1.01, 61), np.ones(61)])
    v = released_limit(15, nominal, data, np.full(2, 2.0), 0.01)
    assert np.all(v <= data[15:31].min(0) + 1e-12)
    assert np.all(v > 0.99)
    data[14:] = np.nan
    assert np.array_equal(released_limit(15, nominal, data, np.full(2, 2.0), 0.01), v)


@pytest.mark.parametrize("first", [6, 15])
def test_two_stage_forecast(first):
    ticks = clock(first)
    assert ticks[0] == 0 and ticks[-1] == 86400
    assert np.all(np.diff(ticks)[::2] == first)
    assert np.all(np.diff(ticks)[1::2] == 30 - first)
    nominal = np.linspace(1.02, 0.98, 31)[:, None]
    measured = nominal * np.linspace(0.992, 1.01, 31)[:, None]
    expected = measured[first:].min()
    measured[first - 1 :] = np.nan
    limit = released_limit(first, nominal, measured, np.array([2.0]), 0.01, 30 - first)
    assert limit[0] == pytest.approx(expected - 1e-8, abs=1e-10)
    with pytest.raises(ValueError):
        released_limit(first, nominal, measured, np.array([2.0]), 0.01, 31 - first)


def test_trapezoid():
    for n in (5, 15, 30, 60):
        for p in (1.0, 1.5, 2.5):
            s = shape(n, 0.39346934, 0.65, p)
            assert s[0] == s[-1] == 0
            assert max(abs(np.diff(s))) <= 0.65 + 1e-12
            assert max(abs(s[:-1] + np.diff(s) / 0.39346934)) <= p + 1e-12


def test_cluster_controllers_match_native_service_prefix():
    from oilfield_energy.workflows.research_case.operation import simulate_local_regions

    seed = 20261110
    members = {}
    for name in catalog().network.members:
        op = setup(name, seed)[0]
        # The service loop reads its horizon from purchase_price. Preserve the complete
        # external plant, local decisions and forecast clocks for this 15 minute check.
        op.study = op.study.model_copy(
            update={"purchase_price": op.study.purchase_price[:1]}
        )
        members[name.upper()] = op
    limits = catalog().cluster_limits
    result = simulate_local_regions(
        members,
        op.sampling,
        limits.import_limit_mw,
        limits.min_power_factor,
        lambda _: None,
    )
    assert result.requested_minutes == 15 and result.failure is None
    for name, rows in result.regions.items():
        path = OUT / "20261110-1440" / (name.lower() + ".json")
        reference = json.loads(path.read_bytes())
        assert [r.model_dump(mode="json") for r in rows] == reference[:15]


def test_paired_screens():
    for seed in (20261110, 20261111):
        a = json.loads((HERE / f"ceiling-{seed}.json").read_bytes())
        b = json.loads((HERE / f"cuts-{seed}.json").read_bytes())
        assert a["baseline_mwh"] == b["baseline"]
        assert len(b["sections"]) == len(a["sections"]) == 6
        assert a["lower_bound_mwh"] > b["cut_mwh"] > a["target_mwh"]
        head = json.loads((HERE / f"headroom-{seed}.json").read_bytes())["scenarios"]
        flex = json.loads((HERE / f"flex-{seed}.json").read_bytes())
        assert head["installed"]["floor_mwh"] == pytest.approx(a["lower_bound_mwh"])
        assert head["extra_capacity"]["gap_mwh"] > 0
        assert flex["fixed"]["objective"] == pytest.approx(a["lower_bound_mwh"])
        assert flex["windows"]["24"]["moved"]["objective"] == pytest.approx(
            a["missing_mwh"]
        )
        assert not flex["windows"]["6"]["fraction"]["feasible"]
        assert (
            b["diagnostic_only"]["all_catalog_ties_unlimited"]["floor_mwh"]
            > a["target_mwh"]
        )
        for path in HERE.glob(f"trial-*-{seed}-0-1440-1-*.json"):
            trial = json.loads(path.read_bytes())
            r = trial["summary"]
            assert len(trial["regions"]) == 6
            assert r["original_mwh"] == pytest.approx(b["baseline"], abs=1e-7)
            assert r["original_cost"] == pytest.approx(
                sum(s["cost"] for s in a["sections"]), abs=1e-5
            )
            assert sum(s["candidate_mwh"] for s in trial["regions"]) == pytest.approx(
                r["candidate_mwh"]
            )
            assert r["candidate_mwh"] >= a["lower_bound_mwh"]
            assert r["reduction_pct"] == pytest.approx(
                100 * (1 - r["candidate_mwh"] / r["original_mwh"])
            )


@pytest.mark.parametrize("seed", [20261110, 20261111])
def test_retained_option_audit(seed):
    audit = json.loads((HERE / f"audit-{seed}.json").read_bytes())
    trial = json.loads(
        (HERE / f"trial-nativecap-{seed}-0-1440-1-0.025-6.json").read_bytes()
    )
    regions = audit["regions"]
    stations = [s for r in regions.values() for s in r["stations"].values()]
    assert len(stations) == 18
    assert sum(s.get("state") == "open" for s in stations) == 3
    assert sum(s.get("in_mwh") == s.get("out_mwh") == 0 for s in stations) == 4
    assert sum(s.get("in_mwh", 0) > 0 and s["pf"] >= 0.9 for s in stations) == 10
    assert regions["xinghe"]["stations"]["xinghe-branch-3"]["export_samples"] == 86400
    assert regions["huaziping"]["bad_pf_seconds"] == list(range(99))
    assert all(
        r["candidate_mwh"] < r["original_mwh"]
        and r["candidate_cost"] < r["original_cost"]
        for r in trial["regions"]
    )
    for r in trial["regions"]:
        assert all(
            r["checks"][k] == 0
            for k in (
                "voltage_fail",
                "thermal_fail",
                "reverse",
                "over",
                "above_availability",
                "device_s_fail",
                "feeder_reverse",
                "ramp_p_minutes",
                "ramp_q_minutes",
            )
        )
    v = audit["totals"]
    s = trial["summary"]
    assert s["original_mwh"] - s["candidate_mwh"] == pytest.approx(
        v["generation_gain"]
        + v["losses_saved"]
        + v["candidate_net_storage_draw"]
        - v["baseline_net_storage_draw"]
    )
