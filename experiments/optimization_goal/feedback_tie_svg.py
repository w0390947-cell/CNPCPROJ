"""Test causal SVG response in hypothetical supplies using frozen native active paths."""

import argparse
import gzip
import json
from hashlib import file_digest, sha256
from math import acos, hypot, tan
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.modules.resources.api import sample_device_path
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence, ClusterSafetyStep

from experiments.optimization_goal.radial_transfer import transfer
from experiments.optimization_goal.screen_tie_transfer import LINKS, newton


def demand(region, observation, state):
    p, q = list(observation.load_p_mw), list(observation.load_q_mvar)
    for i, device in enumerate(region.devices.resources):
        node = region.network.buses.index(device.bus)
        p[node] -= state.p_mw[i]
        q[node] -= state.q_mvar[i]
    return tuple(p), tuple(q)


def flows(topology, inputs):
    ps, qs = (topology.map_values(axis) for axis in zip(*inputs, strict=True))
    for component, p, q in zip(topology.components, ps, qs, strict=True):
        yield component, p, q, radial_point_observation(component.grid, p, q, branch_powers=True)


def adjustments(topology, members, states, traces):
    # The only measurements available when selecting commands are the opening samples.
    inputs = [demand(r, t.external.samples[0], s) for r, s, t in zip(members, states, traces, strict=True)]
    delta = {}
    for component, _, _, point in flows(topology, inputs):
        grid = component.grid
        if not grid.enforce_power_factor or point.pcc_p_mw <= 0:
            continue
        limit = point.pcc_p_mw * tan(acos(grid.pf_min))
        if abs(point.pcc_q_mvar) <= .5 * limit:
            continue
        movement = point.pcc_q_mvar
        # Water filling only among SVGs electrically attached to this source.
        room = {}
        for j, region in enumerate(members):
            for i, device in enumerate(region.devices.resources):
                if device.kind != "svg" or (j, region.network.buses.index(device.bus)) not in component.axes:
                    continue
                current = states[j].q_mvar[i]
                space = device.q.high - current if movement > 0 else current - device.q.low
                room[j, i] = min(region.devices.aggregate_q_ramp_mvar, region.devices.alpha_q * space)
        remaining = abs(movement)
        for key in sorted(room, key=room.get):
            change = min(room[key], remaining / len(room))
            delta[key] = change if movement > 0 else -change
            remaining -= change
            del room[key]
    return delta


def advance(members, states, base, minute, delta):
    paths = []
    for j, (region, state, command) in enumerate(zip(members, states, base, strict=True)):
        model = cluster_model_at(region, minute)
        for factor in (1., .75, .5, .25, .125, .0625, 0.):
            q = tuple(
                state.q_mvar[i] + factor * delta.get((j, i), 0.) / model.alpha_q
                if d.kind == "svg" else command.q_mvar[i] for i, d in enumerate(model.resources)
            )
            try:
                path = sample_device_path(model, state, command.model_copy(update={"q_mvar": q}))
            except ValueError:
                continue
            paths.append(path)
            break
        else:
            raise ValueError(f"no admissible device trajectory at {minute}, {region.region}")
    return paths


def run(header, records, key, scale, use_joint=False, reduce_loss=False):
    a, b, leaf, root = LINKS[key]
    labels = [r.region for r in header.domain.regions]
    ids = [labels.index(a), labels.index(b)]
    members = [header.domain.regions[j] for j in ids]
    topology = transfer(members[0].network, members[1].network, leaf, root, scale)
    states = [records[0].before[j] for j in ids]
    rows = []
    controls = []
    for minute, record in enumerate(records):
        traces = [record.simulation[j] for j in ids]
        if minute != record.minute or record.external_continuation != "certified":
            raise ValueError("native archive is incomplete")
        for region, trace in zip(members, traces, strict=True):
            if (trace.external.bus_ids != region.network.buses
                    or trace.external.resource_ids != tuple(x.resource_id for x in region.devices.resources)):
                raise ValueError("the external samples do not match the network")
        if use_joint:
            from experiments.optimization_goal.transfer_svg_allocator import coordinated

            observations = [demand(r, t.external.samples[0], s) for r, s, t in zip(members, states, traces, strict=True)]
            delta = coordinated(
                members, states, [cluster_model_at(r, minute) for r in members],
                [record.commands[j] for j in ids], flows(topology, observations),
                reduce_loss=reduce_loss,
            )
        else:
            delta = adjustments(topology, members, states, traces)
        paths = advance(members, states, [record.commands[j] for j in ids], minute, delta)
        controls.append([path.samples[-1].state.q_mvar for path in paths])
        for second in range(61):
            inputs = []
            for region, path, trace in zip(members, paths, traces, strict=True):
                selected = path.samples[second].state
                original = trace.device.samples[second].state
                if (selected.p_mw != original.p_mw or selected.storage_energy_mwh != original.storage_energy_mwh
                        or any(selected.q_mvar[i] != original.q_mvar[i]
                               for i, d in enumerate(region.devices.resources) if d.kind != "svg")):
                    raise ValueError(f"active or non-SVG path changed at {minute}/{second}/{region.region}")
                inputs.append(demand(region, trace.external.samples[second], selected))
            if second == 60:
                continue
            values = []
            for component, p, q, point in flows(topology, inputs):
                grid = component.grid
                dp, dv = newton(grid, p, q, point)
                apparent = hypot(point.pcc_p_mw, point.pcc_q_mvar)
                pf = point.pcc_p_mw / apparent if apparent else None
                loading = max(max(s, r) / b.rating_mva for s, r, b in
                              zip(point.sending_mva, point.receiving_mva, grid.branches, strict=True))
                roots = [point.receiving_p_mw[i] for i, line in enumerate(grid.branches) if line.parent == grid.slack]
                values.append({
                    "p": point.pcc_p_mw, "q": point.pcc_q_mvar, "pf": pf,
                    "pf_warning": grid.enforce_power_factor and pf is not None and pf < grid.pf_min,
                    "min_v": min(point.voltage_pu), "max_v": max(point.voltage_pu), "max_loading": loading,
                    "other_violation": (loading > 1 or min(roots) < 0
                                        or not grid.pcc_min_mw <= point.pcc_p_mw <= grid.pcc_max_mw
                                        or min(point.voltage_pu) < grid.voltage_min_pu
                                        or max(point.voltage_pu) > grid.voltage_max_pu),
                    "donor_import": -point.sending_p_mw[component.link] if component.link is not None else None,
                    "receiver_import": point.receiving_p_mw[component.link] if component.link is not None else None,
                    "dp": dp, "dv": dv, "loss": point.pcc_p_mw - sum(p),
                })
            rows.append(values)
        states = [path.samples[-1].state for path in paths]
    return {"commands_endpoint_q": controls, "seconds": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--minutes", type=int, default=3)
    parser.add_argument("--links", nargs="+", choices=LINKS, default=["wangyao", "yaowu"])
    parser.add_argument("--scales", type=float, nargs="+", default=[1.])
    parser.add_argument("--joint", action="store_true")
    parser.add_argument("--reduce-loss", action="store_true")
    args = parser.parse_args()
    if args.reduce_loss and not args.joint:
        parser.error("loss allocation requires joint control")
    raw = args.report.read_bytes()
    report = json.loads(raw)
    h = args.report.with_suffix(".continuation.json").read_bytes()
    archive = args.report.with_suffix(".native-steps.jsonl.gz")
    with archive.open("rb") as stream:
        if (file_digest(stream, "sha256").hexdigest() != report["native_archive"]["sha256"]
                or sha256(h).hexdigest() != report["continuation_sha256"]
                or not 0 < args.minutes <= report["replayed_minutes"]):
            raise ValueError("mismatched archive")
    header = ClusterSafetyEvidence.model_validate_json(h)
    with gzip.open(archive, "rb") as stream:
        records = [ClusterSafetyStep.model_validate_json(stream.readline()) for _ in range(args.minutes)]
    runs = {f"{key}/{scale}": run(header, records, key, scale, args.joint, args.reduce_loss)
            for key in args.links for scale in args.scales}
    with args.output.open("x", encoding="utf8") as stream:
        json.dump({"scope": "offline_svg_response_sampled_only", "runs": runs, "joint": args.joint, "source_sha256": source_digest(),
                   "reduce_loss": args.reduce_loss,
                   "dependencies": {name: sha256(Path(__file__).with_name(name + ".py").read_bytes()).hexdigest()
                                    for name in ("transfer_svg_allocator", "screen_tie_transfer", "radial_transfer")},
                   "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
                   "report_sha256": sha256(raw).hexdigest()}, stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
