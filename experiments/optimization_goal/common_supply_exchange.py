"""Stress recorded exchanges on a hypothetical shared upstream Thevenin equivalent."""

import argparse
import json
from hashlib import sha256
from importlib.metadata import version
from math import fsum, hypot
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.power_flow.contracts import EnvelopeBranch, RadialEnvelope
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from tools.measure_yanan_cluster_objectives import (
    prepare_yanan_objective_case,
    yanan_line_meter_points,
)

from .audit_cluster_exchange_request import read_evidence
from .screen_tie_transfer import newton


def merge(domain, strength, voltage):
    """Ideal voltage-base transformations. Retain every downstream shunt, tap and series impedance."""
    base = domain.regions[0].network.base_mva
    rating = domain.import_limit_mw
    if not 0 < strength < 1 or not rating > 0:
        raise ValueError("positive normalized impedance and rating required")
    z = strength * base / rating
    r = z / hypot(1, 4)
    branches = [
        EnvelopeBranch(
            parent=0, child=1, r_pu=r, x_pu=4 * r, tap=1.0, rating_mva=rating
        )
    ]
    names = ["source", "common"]
    shunts = [0.0, 0.0]
    axes = []
    for region in domain.regions:
        g = region.network
        if g.base_mva != base or g.slack_voltage_pu != 1.0:
            raise ValueError(
                "requires common power base and nominal voltage at each original supply"
            )
        ids = []
        for i, bus in enumerate(g.buses):
            if i == g.slack:
                ids.append(1)
                shunts[1] += g.shunt_q_mvar[i]
            else:
                ids.append(len(names))
                names.append(f"{region.region}/{bus}")
                shunts.append(g.shunt_q_mvar[i])
        axes.append((ids, len(branches)))
        branches.extend(
            b.model_copy(update={"parent": ids[b.parent], "child": ids[b.child]})
            for b in g.branches
        )
    grid = RadialEnvelope(
        network_id="hypothetical-common-source",
        buses=tuple(names),
        base_mva=base,
        slack=0,
        slack_voltage_pu=voltage,
        branches=tuple(branches),
        shunt_q_mvar=tuple(shunts),
        voltage_min_pu=max(r.network.voltage_min_pu for r in domain.regions),
        voltage_max_pu=min(r.network.voltage_max_pu for r in domain.regions),
        pcc_min_mw=0,
        pcc_max_mw=rating,
        pf_min=domain.pf_target,
    )
    return grid, axes


def demands(domain, step, second):
    result = []
    for r, t in zip(domain.regions, step.simulation, strict=True):
        e = t.external
        sample = t.device.samples[second]
        if (
            e.bus_ids != r.network.buses
            or e.resource_ids != tuple(d.resource_id for d in r.devices.resources)
            or sample.elapsed_seconds != second
            or e.policy.step_seconds != 1
        ):
            raise ValueError("clock or axis mismatch")
        p = list(e.samples[second].load_p_mw)
        q = list(e.samples[second].load_q_mvar)
        for d, u, v in zip(
            r.devices.resources, sample.state.p_mw, sample.state.q_mvar, strict=True
        ):
            i = r.network.buses.index(d.bus)
            p[i] -= u
            q[i] -= v
        result.append((p, q))
    return result


def assess(grid, axes, regions, terminals, data, check):
    p = [0.0] * len(grid.buses)
    q = p.copy()
    for (ids, _), (ps, qs) in zip(axes, data, strict=True):
        for i, u, v in zip(ids, ps, qs, strict=True):
            p[i] += u
            q[i] += v
    flow = radial_point_observation(grid, tuple(p), tuple(q), branch_powers=True)
    residual = newton(grid, p, q, flow) if check else None
    loading = max(
        max(x, y) / b.rating_mva
        for b, x, y in zip(
            grid.branches, flow.sending_mva, flow.receiving_mva, strict=True
        )
    )
    issues = []
    active, reactive = flow.pcc_p_mw, flow.pcc_q_mvar
    if not grid.pcc_min_mw <= active <= grid.pcc_max_mw:
        issues.append("joint_import")
    if loading > 1:
        issues.append("capacity")
    regional = {}
    meters = {}
    for r, (ids, start), (ps, qs), lines in zip(
        regions, axes, data, terminals, strict=True
    ):
        g = r.network
        if any(
            not g.voltage_min_pu <= flow.voltage_pu[i] <= g.voltage_max_pu for i in ids
        ):
            issues.append(f"{r.region}/voltage")
        roots = [start + j for j, b in enumerate(g.branches) if b.parent == g.slack]
        rp = ps[g.slack] + fsum(flow.sending_p_mw[j] for j in roots)
        rq = (
            qs[g.slack]
            + fsum(flow.sending_q_mvar[j] for j in roots)
            - g.shunt_q_mvar[g.slack] * flow.voltage_pu[1] ** 2
        )
        regional[r.region] = [rp, rq]
        if not g.pcc_min_mw <= rp <= g.pcc_max_mw:
            issues.append(f"{r.region}/import")
        for j in r.required_receiving_branches:
            if flow.receiving_p_mw[start + j] < 0:
                issues.append(f"{r.region}/feeder-{j}")
        for name, item in lines.items():
            if item is None:
                meters[name] = None
            else:
                j, receiving, scale = item
                meters[name] = scale * (
                    flow.receiving_p_mw[start + j]
                    if receiving
                    else -flow.sending_p_mw[start + j]
                )
    if (
        max(
            abs(fsum(v[i] for v in regional.values()) - w)
            for i, w in enumerate((flow.receiving_p_mw[0], flow.receiving_q_mvar[0]))
        )
        > 1e-6
    ):
        raise ValueError("common bus balance failed")
    return dict(
        p=active,
        q=reactive,
        loss=active - fsum(p),
        voltage=flow.voltage_pu[1],
        low=min(flow.voltage_pu),
        high=max(flow.voltage_pu),
        loading=loading,
        regions=regional,
        meters=meters,
        issues=issues,
        newton=residual,
    )


def mapping(domain, prepared, studies):
    result = []
    for r, identity in zip(domain.regions, prepared.identities, strict=True):
        lines = {}
        for line in yanan_line_meter_points(
            r.region, studies[r.region].daily_power_factor_lines
        ):
            key = f"{r.region}/{line.branch_id}"
            if line.flow_branch_id not in identity.branch_ids:
                lines[key] = None
                continue
            j = identity.branch_ids.index(line.flow_branch_id)
            g = r.network
            edge = g.branches[j]
            if line.station_bus not in (g.buses[edge.child], g.buses[edge.parent]):
                raise ValueError("wrong terminal")
            lines[key] = (
                j,
                line.station_bus == g.buses[edge.child],
                line.parallel_meter.power_fraction if line.parallel_meter else 1.0,
            )
        result.append(lines)
    return result


def run(path, output, prepared, studies, revision):
    raw = path.read_bytes()
    report = json.loads(raw)
    if report["revision"] != revision or source_digest() != report["source_sha256"]:
        raise ValueError("source or case mismatch")
    audit = json.loads(path.with_suffix(".audit.json").read_bytes())
    if audit["report_sha256"] != sha256(raw).hexdigest():
        raise ValueError("unpaired report")
    trial = read_evidence(path.with_suffix(".safety.json"), report["safety_sha256"])
    capture = next(
        p
        for p in path.parent.glob("*.horizon-4.safety.json")
        if sha256(p.read_bytes()).hexdigest() == report["capture_sha256"]
    )
    reference = read_evidence(capture, report["capture_sha256"])
    domain = trial.domain
    if reference.domain != domain:
        raise ValueError("domain mismatch")
    terminals = mapping(domain, prepared, studies)
    start = report["opening_offset"]
    cases = []
    for impedance, u in ((0.03, 1.0), (0.12, 1.0), (0.12, 0.98), (0.12, 1.02)):
        grid, axes = merge(domain, impedance, u)
        records = []
        for k in range(start, start + 2):
            left, right = reference.steps[k], trial.steps[k]
            if tuple(t.external for t in left.simulation) != tuple(
                t.external for t in right.simulation
            ):
                raise ValueError("different disturbances")
            for t in range(61):
                pair = [
                    assess(
                        grid,
                        axes,
                        domain.regions,
                        terminals,
                        demands(domain, step, t),
                        t in (0, 30, 60),
                    )
                    for step in (left, right)
                ]
                records.append(
                    dict(minute=k, second=t, reference=pair[0], actual=pair[1])
                )
        cases.append(dict(z=impedance, source_voltage=u, records=records))
        print(
            path.stem,
            impedance,
            u,
            sum(bool(row["actual"]["issues"]) for row in records),
            flush=True,
        )
    with output.open("x", encoding="utf8") as stream:
        json.dump(
            dict(
                scope="synthetic_shared_source_fixed_actions_not_field_topology_or_continuous_proof",
                case=revision,
                report_sha256=sha256(raw).hexdigest(),
                script=sha256(Path(__file__).read_bytes()).hexdigest(),
                source=source_digest(),
                pypower=version("PYPOWER"),
                cases=cases,
            ),
            stream,
            allow_nan=False,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True)
    frozen, profiles, prepared = prepare_yanan_objective_case(
        Path("artifacts/research-versions"), SecondInputPolicy()
    )
    studies = {n: v.study for n, v in profiles.profiles}
    for path in args.reports:
        run(path, args.output / path.name, prepared, studies, frozen.revision)
