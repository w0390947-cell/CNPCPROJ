"""Necessary import bounds on a held radial window, with lossless optimistic storage."""

import argparse
import json
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import downstream_buses
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain


def bounds(study, buses, limit):
    indices = [i for i, bus in enumerate(study.network["buses"]) if bus["bus_id"] in buses]
    generators = [d for d in (*study.wind, *study.pv) if d.bus in buses]
    stores = [s for s in study.storage if s.bus in buses]
    hour = F(study.step_minutes, 60)
    duration = hour * study.periods
    tolerance = F(study.terminal_energy_tolerance_mwh)
    energy = F(0)
    for s in stores:
        floor = F(s.minimum_mwh)
        if s.terminal_mwh is not None:
            floor = max(floor, F(s.terminal_mwh) - tolerance)
        energy += min(duration * F(s.power_mw), max(F(0), F(s.initial_mwh) - floor))
    demand = [sum((F(load[i]) for i in indices), F(0)) for load in study.p_load_mw]
    supply = [sum((F(d.available_mw[t]) for d in generators), F(0)) for t in range(study.periods)]
    net = [a - b for a, b in zip(demand, supply, strict=True)]
    # Explicit opening measurements cannot change at t=0. All unspecified
    # devices are allowed to deliver their full power with zero response delay.
    opening = demand[0] - sum(
        F(d.initial_p.value) if d.initial_p is not None else F(d.available_mw[0]) for d in generators
    ) - sum(F(s.power_mw) for s in stores)
    imported = sum(net, F(0)) * hour - energy
    # A one-second ramp at a hold boundary can reduce the integrated
    # net demand. Allow either endpoint independently for each input.
    switch = sum((
        sum((abs(F(a[i]) - F(b[i])) for i in indices), F(0))
        + sum((abs(F(d.available_mw[t+1]) - F(d.available_mw[t])) for d in generators), F(0))
        for t, (a, b) in enumerate(zip(study.p_load_mw, study.p_load_mw[1:]))
    ), F(0)) / 3600
    return dict(limit_mw=limit, storage_discharge_upper_mwh=upper(energy),
                minimum_net_load_mw=list(map(lower, net)), minimum_import_mwh=lower(imported),
                energy_deficit_mwh=lower(max(F(0), imported - F(limit)*duration)),
                transition_allowance_mwh=upper(switch),
                one_second_transition_deficit_mwh=lower(max(F(0), imported - switch - F(limit)*duration)),
                opening_import_lower_mw=lower(opening),
                opening_deficit_mw=lower(max(F(0), opening - F(limit))))


def inspect(case_raw, result_raw):
    case = NetworkResearchCase.model_validate_json(case_raw)
    study = case.fleet_profile
    single = json.loads(result_raw)["single_execution"]
    domain = UnifiedDomain.model_validate(single["unified"]["domain"])
    net = domain.network
    if (study is None or study.curve_interpolation != "hold" or case.storage_energy_events
            or case.execution_events or case.device_command_events
            or tuple(b["bus_id"] for b in study.network["buses"]) != net.buses
            or study.pcc_max_mw != net.pcc_max_mw or any(b.r_pu < 0 for b in net.branches)
            or len(domain.forecasts) != study.periods * study.step_minutes):
        raise ValueError("requires a matched held radial case without overrides")
    for k, forecast in enumerate(domain.forecasts):
        t = k // study.step_minutes
        if (tuple((v.bus, v.p_mw.low, v.p_mw.high) for v in forecast.loads)
                != tuple(zip(net.buses, study.p_load_mw[t], study.p_load_mw[t], strict=True))
                or {g.resource_id: g.minimum_available_mw for g in forecast.generation}
                != {d.id: d.available_mw[t] for d in (*study.wind, *study.pv)}):
            raise ValueError("only deterministic held loads and availability are supported")
    out = {"PCC": bounds(study, set(net.buses), net.pcc_max_mw)}
    for branch, identity, subtree in zip(net.branches, single["initial_network"]["branches"],
                                          downstream_buses(net), strict=True):
        key = identity["id"]
        if key in out:
            raise ValueError("ambiguous cut identity")
        out[key] = bounds(study, {net.buses[i] for i in subtree}, branch.rating_mva)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = json.loads(args.report.read_bytes())
    source = args.report.with_suffix(".case.json").read_bytes()
    raw = args.report.with_suffix(".result.json").read_bytes()
    if (sha256(source).hexdigest() != data["case_sha256"] or sha256(raw).hexdigest() != data["result_sha256"]
            or data["first_period"] != 0 or data["periods"] != len(json.loads(source)["fleet_profile"]["p_load_mw"])):
        raise ValueError("report does not bind the complete window")
    cuts = inspect(source, raw)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(dict(scope="necessary_lossless_continuous_active_energy_and_opening_power_only",
                       case_sha256=data["case_sha256"], result_sha256=data["result_sha256"],
                       script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(), cuts=cuts),
                  f, indent=2, allow_nan=False)
