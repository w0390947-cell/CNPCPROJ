"""Offline, fixed-dispatch stress test of hypothetical cross-area supply paths."""

import argparse
import gzip
import json
from hashlib import file_digest, sha256
from importlib.metadata import version
from math import hypot
from pathlib import Path

import numpy as np
from pypower.idx_brch import PF, PT, QF, QT
from pypower.idx_bus import BS, BUS_I, BUS_TYPE, PD, QD, VM
from pypower.idx_gen import GEN_BUS, GEN_STATUS, MBASE, PG, QG, VG
from pypower.ppoption import ppoption
from pypower.runpf import runpf

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence, ClusterSafetyStep

from .radial_transfer import transfer

LINKS = {
    "huaping": ("HUAZIPING", "PINGQIAO", "hz_35_line313", "pq_35_i"),
    "wangyao": ("XINZHAI", "SHAJI", "wt_35_other313", "ya_35"),
    "yaowu": ("XINZHAI", "SHAJI", "wy_35_other312", "ya_35"),
}


def newton(grid, p, q, point):
    bus = np.zeros((len(p), 13))
    bus[:, BUS_I] = range(len(bus))
    bus[:, BUS_TYPE] = 1
    bus[grid.slack, BUS_TYPE] = 3
    bus[:, BS] = grid.shunt_q_mvar
    bus[:, VM] = 1
    bus[:, PD], bus[:, QD] = p, q
    gen = np.zeros((1, 21))
    gen[0, [GEN_BUS, VG, MBASE, GEN_STATUS]] = grid.slack, grid.slack_voltage_pu, grid.base_mva, 1
    branches = np.array([
        [b.parent, b.child, b.r_pu, b.x_pu, 0, b.rating_mva, b.rating_mva,
         b.rating_mva, b.tap, 0, 1, -360, 360] for b in grid.branches
    ])
    solved, ok = runpf(dict(version="2", baseMVA=grid.base_mva, bus=bus, gen=gen, branch=branches),
                       ppoption(OUT_ALL=0, VERBOSE=0, PF_ALG=1, PF_TOL=1e-11))
    if not ok:
        raise ValueError("Newton solve failed")
    power_error = max(
        abs(solved["gen"][0, PG] - point.pcc_p_mw), abs(solved["gen"][0, QG] - point.pcc_q_mvar),
        *(np.max(abs(solved["branch"][:, k] - ref)) for k, ref in (
            (PF, point.sending_p_mw), (QF, point.sending_q_mvar),
            (PT, -np.array(point.receiving_p_mw)), (QT, -np.array(point.receiving_q_mvar)),
        )),
    )
    voltage_error = np.max(abs(solved["bus"][:, VM] - point.voltage_pu))
    if not (voltage_error < 1e-7 and power_error < 1e-6):
        raise ValueError("inconsistent AC solutions")
    return power_error, voltage_error


def sample(variant, demand, check):
    p_rows, q_rows = (variant.map_values(values) for values in zip(*demand, strict=True))
    result = {"loss_mw": 0.0, "min_v": 1.0, "max_v": 1.0, "max_loading": 0.0, "min_pf": 1.0,
              "max_power_error": 0.0, "max_voltage_error": 0.0}
    failed = set()
    for component, p, q in zip(variant.components, p_rows, q_rows, strict=True):
        grid = component.grid
        point = radial_point_observation(grid, p, q, branch_powers=True)
        if check:
            dp, dv = newton(grid, p, q, point)
            result["max_power_error"] = max(result["max_power_error"], dp)
            result["max_voltage_error"] = max(result["max_voltage_error"], dv)
        result["loss_mw"] += point.pcc_p_mw - sum(p)
        result["min_v"] = min(result["min_v"], min(point.voltage_pu))
        result["max_v"] = max(result["max_v"], max(point.voltage_pu))
        loading = max(max(s, r) / b.rating_mva for s, r, b in
                      zip(point.sending_mva, point.receiving_mva, grid.branches, strict=True))
        result["max_loading"] = max(result["max_loading"], loading)
        apparent = hypot(point.pcc_p_mw, point.pcc_q_mvar)
        pf = point.pcc_p_mw / apparent if apparent else 1.0
        result["min_pf"] = min(result["min_pf"], pf)
        if grid.enforce_power_factor and pf < grid.pf_min:
            failed.add("instant_pf")
        if not grid.pcc_min_mw <= point.pcc_p_mw <= grid.pcc_max_mw:
            failed.add("pcc")
        if min(point.voltage_pu) < grid.voltage_min_pu or max(point.voltage_pu) > grid.voltage_max_pu:
            failed.add("voltage")
        if loading > 1:
            failed.add("capacity")
        if any(point.receiving_p_mw[k] < 0 for k, b in enumerate(grid.branches) if b.parent == grid.slack):
            failed.add("root_export")
        if component.link is not None:
            i = component.link
            result["donor_station_import_mw"] = -point.sending_p_mw[i]
            result["receiver_station_import_mw"] = point.receiving_p_mw[i]
            if point.receiving_p_mw[i] < 0:
                failed.add("reverse_transfer")
    return result, failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--minutes", type=int, default=1)
    parser.add_argument("--stride", type=int, default=1)
    parser.add_argument("--scales", nargs="+", type=float, default=(1., 2.))
    args = parser.parse_args()
    raw = args.report.read_bytes()
    report = json.loads(raw)
    archive = args.report.with_suffix(".native-steps.jsonl.gz")
    header = args.report.with_suffix(".continuation.json").read_bytes()
    with archive.open("rb") as stream:
        if (file_digest(stream, "sha256").hexdigest() != report["native_archive"]["sha256"]
                or sha256(header).hexdigest() != report["continuation_sha256"]
                or not 0 < args.minutes <= report["replayed_minutes"] or args.stride <= 0 or 60 % args.stride):
            raise ValueError("invalid evidence clock or archive digest")
    domain = ClusterSafetyEvidence.model_validate_json(header).domain
    regions = {r.region: r for r in domain.regions}
    cases = {}
    for name, (a, b, stub, bus) in LINKS.items():
        for scale in args.scales:
            variant = transfer(regions[a].network, regions[b].network, stub, bus, scale)
            for j, region in enumerate((regions[a], regions[b])):
                if any((j, region.network.buses.index(u.bus)) in variant.isolated for u in region.devices.resources):
                    raise ValueError("supply variant disconnects a resource")
            cases[f"{name}/{scale}"] = (a, b, variant)
    rows = {key: [] for key in cases}
    with gzip.open(archive, "rb") as stream:
        for minute in range(args.minutes):
            step = ClusterSafetyStep.model_validate_json(stream.readline())
            if step.minute != minute or step.external_continuation != "certified":
                raise ValueError("inconsistent source clock")
            for second in range(0, 60, args.stride):
                demand = {}
                for region, trace in zip(domain.regions, step.simulation, strict=True):
                    if trace.external.bus_ids != region.network.buses or trace.external.resource_ids != tuple(
                        r.resource_id for r in region.devices.resources
                    ):
                        raise ValueError("external injection axes differ")
                    load = trace.external.samples[second]
                    state = trace.device.samples[second].state
                    p, q = list(load.load_p_mw), list(load.load_q_mvar)
                    for i, resource in enumerate(region.devices.resources):
                        bus = region.network.buses.index(resource.bus)
                        p[bus] -= state.p_mw[i]
                        q[bus] -= state.q_mvar[i]
                    demand[region.region] = (tuple(p), tuple(q))
                for key, (a, b, variant) in cases.items():
                    metrics, failed = sample(variant, (demand[a], demand[b]), True)
                    rows[key].append({"second": (report["minutes"][0] + minute)*60 + second,
                                      "flags": sorted(failed), **metrics})
    with args.output.open("x", encoding="utf8") as out:
        json.dump({"scope": "offline_alternate_supply_samples_only", "pypower": version("PYPOWER"),
                   "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
                   "topology_sha256": sha256(Path(__file__).with_name("radial_transfer.py").read_bytes()).hexdigest(),
                   "source_sha256": source_digest(), "report_sha256": sha256(raw).hexdigest(),
                   "mapping": LINKS, "rows": rows}, out, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
