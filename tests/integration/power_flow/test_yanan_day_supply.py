"""Check the selected supply mode through the Web fleet input adapter."""

from math import hypot, sqrt
from pathlib import Path

import pytest

from oilfield_energy.bootstrap.adapters.local_operation import prepare_local_region
from oilfield_energy.bootstrap.adapters.single_fleet_input import FleetProfile, prepare_interval_profile
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.research_case.contracts import LocalOperatingRules
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase
from oilfield_energy.workflows.research_case.contracts_fleet import SingleFleetProfile


CASE_DIR = Path(__file__).resolve().parents[3] / "configs" / "cases"


def test_local_svg_holds_its_output_across_minutes_above_target(monkeypatch):
    case = NetworkResearchCase.model_validate_json((CASE_DIR / "xinghe-day.json").read_bytes())
    study = case.fleet_profile.model_copy(update={"local_rules": LocalOperatingRules()})
    member, _, identity = prepare_local_region(
        FleetProfile(study, case.network.regions[0], "a" * 64), "XINGHE",
        SecondInputPolicy(step_seconds=10), cluster=False,
    )
    bus = identity.bus_ids.index("jd_10")
    external = member.external

    def cycle(minute):
        template = external(minute)
        p = [0.0] * len(identity.bus_ids)
        q = p.copy()
        p[bus] = 5.0
        q[bus] = 3.0 if minute == 0 else 2.37
        samples = tuple(sample.model_copy(update={
            "load_p_mw": tuple(p), "load_q_mvar": tuple(q),
            "available_mw": (0.0,) * len(sample.available_mw),
        }) for sample in template.samples)
        return template.model_copy(update={"samples": samples})

    monkeypatch.setattr(member, "external", cycle)
    first = member.minute(0)[0].svg_power_factor["svg_jd"]
    second = member.minute(1)[0].svg_power_factor["svg_jd"]
    assert first.output_mvar > 1.0
    assert first.power_factor == pytest.approx(0.95, abs=1e-5)
    assert second.power_factor == pytest.approx(0.98, abs=0.001)
    assert second.output_mvar == pytest.approx(first.output_mvar, abs=1e-8)


@pytest.mark.parametrize(
    "region,pcc,banks,open_meters",
    [
        ("huaziping", "huaziping_upstream", {"hz-main-pair": 13.9742108}, set()),
        ("yushu", "yushu_upstream", {"ys-main-pair": 22.5}, {"yushu-branch-2"}),
        ("pingqiao", "pq_35_line312", {}, {"pingqiao-branch-2"}),
        ("shaji", "shaji_upstream", {"shaji-branch-7": 10}, set()),
        ("xinzhai", "xinzhai_upstream", {}, {"L02"}),
        ("xinghe", "xinghe_upstream", {"xingkang-pair": sqrt(3) * 110 * 2 * 450 / 1000}, set()),
    ],
)
def test_day_supply_topology_and_meters(region, pcc, banks, open_meters):
    case = NetworkResearchCase.model_validate_json((CASE_DIR / f"{region}-day.json").read_bytes())
    study = case.fleet_profile
    assert study is not None and study.periods * study.step_minutes == 1440
    _, port, identity = prepare_interval_profile(study, case.network.regions[0])
    assert port.inputs.pcc == pcc
    for device in port.domain.devices.resources:
        if device.kind == "wind":
            assert device.q.low == 0
            assert device.q_over_p == 0.333
            assert device.q.high == pytest.approx(device.p.high * 0.333)
            assert device.s_mva == pytest.approx(hypot(device.p.high, device.q.high))
        if device.kind == "pv":
            assert device.q.low == device.q.high == 0
    branches = dict(zip(identity.branch_ids, port.domain.network.branches, strict=True))
    for branch_id, capacity in banks.items():
        assert branches[branch_id].rating_mva == pytest.approx(capacity)
    if region == "shaji":
        yaoshan = branches["shaji-branch-7"]
        assert hypot(yaoshan.r_pu, yaoshan.x_pu) == pytest.approx(0.0691)
        assert yaoshan.tap == pytest.approx(10 / 10.5)
        meter = next(svg.power_factor_control for svg in study.svg if svg.id == "svg_ya")
        assert (meter.branch_id, meter.bus_id, meter.meter_source) == (
            "shaji-branch-7", "ya_10", "equivalent",
        )
    assert {line.branch_id for line in study.daily_power_factor_lines
            if line.flow_branch_id not in branches} == open_meters
    nodes = {node.id: node for node in case.network.regions[0].nodes}
    transformers = {row["branch_id"] for row in study.network["branches"] if row["kind"] == "transformer"}
    for svg in study.svg:
        meter = svg.power_factor_control
        assert meter is not None and meter.target == 0.95 and meter.branch_id in transformers
        branch = branches[meter.branch_id]
        assert meter.bus_id == identity.bus_ids[branch.child]
        low_side = nodes[meter.bus_id]
        assert low_side.station == nodes[svg.bus].station
        assert low_side.voltage_kv < nodes[identity.bus_ids[branch.parent]].voltage_kv
    if region == "xinghe":
        parallel = [line for line in study.daily_power_factor_lines if line.flow_branch_id == "xingkang-pair"]
        assert {line.branch_id for line in parallel} == {"xinghe-branch-1", "xinghe-branch-2"}
        assert all(line.parallel_meter.power_fraction == 0.5 for line in parallel)


def test_wuyang_grounding_interval_and_production_feeders():
    case = NetworkResearchCase.model_validate_json((CASE_DIR / "xinzhai-day.json").read_bytes())
    study = case.fleet_profile
    _, port, identity = prepare_interval_profile(study, case.network.regions[0])
    index = identity.bus_ids.index
    branches = dict(zip(identity.branch_ids, port.domain.network.branches, strict=True))
    grounding = branches["L38"]
    assert grounding.parent == index("wy_10") and grounding.child == index("wy_10_f110")
    assert grounding.rating_mva == pytest.approx(sqrt(3) * 10 * 12 / 1000)
    feeders = [branches[f"L{i}"] for i in range(21, 29)]
    for p, q in zip(study.p_load_mw, study.q_load_mvar, strict=True):
        assert p[grounding.child] == q[grounding.child] == 0
        for line in feeders:
            assert 0 < hypot(p[line.child], q[line.child]) < line.rating_mva


def test_shaji_grounding_equipment_and_yaoshan_feeder_loads():
    case = NetworkResearchCase.model_validate_json((CASE_DIR / "shaji-day.json").read_bytes())
    study = case.fleet_profile
    _, port, identity = prepare_interval_profile(study, case.network.regions[0])
    index = identity.bus_ids.index
    for p, q in zip(study.p_load_mw, study.q_load_mvar, strict=True):
        assert p[index("px_10_f115")] == q[index("px_10_f115")] == 0
        for n in (111, 112, 114, 115):
            j = index(f"ya_10_f{n}")
            assert p[j] > 0 and q[j] > 0
            if n in (111, 112):
                assert p[j] <= 1.0
            if n == 114:
                assert hypot(p[j], q[j]) <= 0.63
    for n, amps in ((111, 76), (112, 76), (114, 38), (115, 144)):
        branch = port.domain.network.branches[identity.branch_ids.index(f"ya-feeder-{n}")]
        assert (branch.parent, branch.child) == (index("ya_10"), index(f"ya_10_f{n}"))
        assert branch.rating_mva == pytest.approx(sqrt(3) * 10 * amps / 1000)


@pytest.mark.parametrize("region,bus,voltage_kv,measured_mvar", [
    ("huaziping", "hz_10_i", 10.61, 1.65358),
    ("yushu", "ys_10_i", 10.29, 0.78310),
    ("pingqiao", "pq_10_ii", 10.74, 0.0),
    ("shaji", "lp_10", 10.0, 0.0),
    ("xinzhai", "wt_10", 10.0, 0.0),
    ("xinghe", "xh_10", 10.0, 0.0),
])
def test_fixed_capacitors_in_planning_and_ac(region, bus, voltage_kv, measured_mvar):
    case = NetworkResearchCase.model_validate_json((CASE_DIR / f"{region}-day.json").read_bytes())
    _, port, identity = prepare_interval_profile(case.fleet_profile, case.network.regions[0])
    shunts = port.domain.network.shunt_q_mvar
    assert port.inputs.shunt_q_mvar == shunts
    i = identity.bus_ids.index(bus)
    assert shunts[i] * (voltage_kv / 10) ** 2 == pytest.approx(measured_mvar)
    assert all(value == 0 for j, value in enumerate(shunts) if j != i)
    if region == "pingqiao":
        bank = next(s for s in case.fleet_profile.network["shunts"] if s["shunt_id"] == "pq-cap-162")
        assert bank["normally_in_service"] and bank["default_steps"] == 0
    if region == "shaji":
        assert {s["shunt_id"] for s in case.fleet_profile.network["shunts"]
                if s["shunt_id"].startswith("lp-")} == {"lp-cap-161"}
        assert any(s.id == "svg_lp" and s.s_mva == 6 for s in case.fleet_profile.svg)


def test_xinghe_supply_reaches_feeders_through_the_station_transformers():
    case = NetworkResearchCase.model_validate_json((CASE_DIR / "xinghe-day.json").read_bytes())
    study = case.fleet_profile
    _, port, identity = prepare_interval_profile(study, case.network.regions[0])
    incoming = {
        identity.bus_ids[b.child]: (identity.bus_ids[b.parent], branch_id)
        for branch_id, b in zip(identity.branch_ids, port.domain.network.branches, strict=True)
    }
    meters = {svg.id: svg.power_factor_control for svg in study.svg}
    for station, feeder in (("hn", "118"), ("xb", "114"), ("xh", "118")):
        low_bus = f"{station}_10"
        high_bus = f"{station}_35"
        parent, branch_id = incoming[low_bus]
        assert parent == high_bus
        assert incoming[f"{low_bus}_f{feeder}"][0] == low_bus
        if station in ("hn", "xb"):
            meter = meters[f"svg_{station}"]
            assert (meter.branch_id, meter.bus_id, meter.meter_source) == (
                branch_id, low_bus, "equivalent",
            )
    assert (meters["svg_xh"].branch_id, meters["svg_xh"].bus_id) == (
        incoming["xh_35"][1], "xh_35",
    )


@pytest.mark.parametrize(
    "region, branch_id, r, x, mva, energized",
    [
        ("shaji", "lp-main-pair", 0.00257142416, 0.03748649475, 19.933686043, True),
        ("shaji", "px-main-pair", 0.00500001974, 0.03774512255, 19.960680841, True),
        ("xinzhai", "wt-main-pair", 0.00613521303, 0.04253226358, 16.219681839, True),
        ("xinzhai", "by-main-pair", 0.00615691146, 0.04554014553, 15.167189361, True),
        ("xinzhai", "wy-main-pair", 0.00444717397, 0.03492664105, 21.898040475, True),
        ("pingqiao", "pingqiao-branch-6", 0.01, 0.07069625167, 10, True),
        ("pingqiao", "pingqiao-branch-7", 0.01, 0.06584496944, 10, False),
    ],
)
def test_nameplate_impedance_and_capacity(region, branch_id, r, x, mva, energized):
    case = NetworkResearchCase.model_validate_json((CASE_DIR / f"{region}-day.json").read_bytes())
    study = case.fleet_profile
    inventory = case.network.regions[0]
    stored = next(b for b in study.network["branches"] if b["branch_id"] == branch_id)
    recorded = next(
        b for b in inventory.branches
        if (b.start, b.end) == (stored["from_bus_id"], stored["to_bus_id"])
    )
    # Golden values from the unit nameplates (source PDF pp. 5–8), on a 10 MVA base.
    expected = pytest.approx((r, x, mva), rel=1e-8)
    assert (stored["r_pu"], stored["x_pu"], recorded.rating_mva) == expected
    assert stored["s_max_mva"] == recorded.rating_mva
    assert stored["normally_in_service"] is energized
    _, port, identity = prepare_interval_profile(study, inventory)
    if energized:
        branch = port.domain.network.branches[identity.branch_ids.index(branch_id)]
        assert (branch.r_pu, branch.x_pu, branch.rating_mva) == expected
    else:
        assert branch_id not in identity.branch_ids


@pytest.mark.parametrize(
    "region, branch_id, name, kv, amps",
    [
        ("huaziping", "huaziping-branch-6", "314 化镰线 · 站侧", 35, 78),
        ("huaziping", "huaziping-branch-7", "化镰线 · 镰刀湾侧", 35, 78),
        ("pingqiao", "pingqiao-branch-1", "312 坪庆线", 35, 270),
        ("pingqiao", "pingqiao-branch-19", "119线与 LK2 联络", 10, 300),
        ("xinzhai", "L04", "312／311 杨武线", 35, 272),
        ("xinzhai", "L07", "312 姚武线", 35, 288),
        ("shaji", "shaji-branch-26", "姚山113线", 10, 38),
    ],
)
def test_current_based_line_rating_reaches_dispatch(region, branch_id, name, kv, amps):
    case = NetworkResearchCase.model_validate_json((CASE_DIR / f"{region}-day.json").read_bytes())
    inventory = case.network.regions[0]
    recorded = next(branch for branch in inventory.branches if branch.name == name)
    expected = pytest.approx(sqrt(3) * kv * amps / 1000)
    assert recorded.rating_mva == expected
    _, port, identity = prepare_interval_profile(case.fleet_profile, inventory)
    assert port.domain.network.branches[identity.branch_ids.index(branch_id)].rating_mva == expected


@pytest.mark.parametrize("region,branch_id,capacity,impedance,base,tap", [
    ("huaziping", "hz-main-pair", 13.974210801, None, 10, (35 * 1.025 / 10.5) / (35 / 10)),
    ("shaji", "shaji-branch-36", 5, 0.0691, 10, 1),
    ("xinghe", "xh-35-10-equivalent", 10, 0.075, 10, 1),
    ("xinghe", "xinghe-branch-4", 25, 0.10, 10, 1),
])
def test_assumed_transformers_on_network_base(region, branch_id, capacity, impedance, base, tap):
    case = NetworkResearchCase.model_validate_json((CASE_DIR / f"{region}-day.json").read_bytes())
    _, port, identity = prepare_interval_profile(case.fleet_profile, case.network.regions[0])
    i = identity.branch_ids.index(branch_id)
    branch = port.domain.network.branches[i]
    assert branch.tap == pytest.approx(tap)
    assert branch.rating_mva == pytest.approx(capacity)
    assert port.inputs.branches[i].tap_ratio == pytest.approx(tap)
    if impedance is not None:
        assert hypot(branch.r_pu, branch.x_pu) == pytest.approx(impedance * base / capacity)


def test_isolated_line_rating_stays_in_inventory():
    case = NetworkResearchCase.model_validate_json((CASE_DIR / "yushu-day.json").read_bytes())
    inventory = case.network.regions[0]
    recorded = next(branch for branch in inventory.branches if branch.name == "312 西榆线")
    assert recorded.rating_mva == pytest.approx(sqrt(3) * 35 * 288 / 1000)
    _, _, identity = prepare_interval_profile(case.fleet_profile, inventory)
    assert "yushu-branch-2" not in identity.branch_ids


def test_parallel_line_energy_cannot_be_counted_twice():
    case = NetworkResearchCase.model_validate_json((CASE_DIR / "xinghe-day.json").read_bytes())
    raw = case.fleet_profile.model_dump()
    first, second, _ = raw["daily_power_factor_lines"]
    first["parallel_meter"]["power_fraction"] = second["parallel_meter"]["power_fraction"] = 1.0
    with pytest.raises(ValueError, match="more than the terminal power"):
        SingleFleetProfile.model_validate(raw)


def test_open_feeder_cannot_hide_a_connection_between_two_energized_buses():
    case = NetworkResearchCase.model_validate_json((CASE_DIR / "yushu-day.json").read_bytes())
    raw = case.fleet_profile.model_dump()
    stub = raw["isolated_branches"][0]
    stub.update(from_bus_id="yushu_upstream", to_bus_id="ys_35_i")
    with pytest.raises(ValueError, match="disconnected endpoint"):
        SingleFleetProfile.model_validate(raw)
