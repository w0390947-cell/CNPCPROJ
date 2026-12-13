"""Recreate a joint SVG run and certify the AC supplies between native samples."""

import argparse
import gzip
import json
from hashlib import file_digest, sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.workflows.cluster_execution.api import cluster_model_at
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyEvidence, ClusterSafetyStep

from experiments.optimization_goal.continuous_supply import SupplyBounds, exact_net
from experiments.optimization_goal.feedback_tie_svg import advance, demand, flows
from experiments.optimization_goal.radial_transfer import transfer
from experiments.optimization_goal.screen_tie_transfer import LINKS
from experiments.optimization_goal.transfer_svg_allocator import coordinated


def audit(header, records, name, run):
    key, scale = name.split("/")
    a, b, leaf, root = LINKS[key]
    labels = [r.region for r in header.domain.regions]
    ids = [labels.index(a), labels.index(b)]
    members = [header.domain.regions[j] for j in ids]
    topology = transfer(members[0].network, members[1].network, leaf, root, float(scale))
    stats = [SupplyBounds(c.grid, c.link) for c in topology.components]
    states = [records[0].before[j] for j in ids]
    for minute, record in enumerate(records):
        if record.minute != minute or record.external_continuation != "certified":
            raise ValueError("incomplete native record")
        traces = [record.simulation[j] for j in ids]
        for region, trace in zip(members, traces, strict=True):
            if (trace.external.bus_ids != region.network.buses
                    or trace.external.resource_ids != tuple(x.resource_id for x in region.devices.resources)
                    or len(trace.external.samples) != 61 or len(trace.device.samples) != 61):
                raise ValueError("unmatched trace axes")
        observed = [demand(r, t.external.samples[0], s)
                    for r, t, s in zip(members, traces, states, strict=True)]
        commands = [record.commands[j] for j in ids]
        delta = coordinated(members, states, [cluster_model_at(r, minute) for r in members],
                            commands, flows(topology, observed), reduce_loss=True)
        paths = advance(members, states, commands, minute, delta)
        if [list(path.samples[-1].state.q_mvar) for path in paths] != run["commands_endpoint_q"][minute]:
            raise ValueError(f"SVG response mismatch at {minute}")
        samples = [[] for _ in stats]
        for t in range(61):
            points = []
            for region, path, trace in zip(members, paths, traces, strict=True):
                revised = path.samples[t].state
                original = trace.device.samples[t].state
                if (revised.p_mw != original.p_mw
                        or revised.storage_energy_mwh != original.storage_energy_mwh
                        or any(revised.q_mvar[i] != original.q_mvar[i]
                               for i, d in enumerate(region.devices.resources) if d.kind != "svg")):
                    raise ValueError("non-SVG trajectory changed")
                points.append(exact_net(region, trace.external.samples[t], revised))
            ps, qs = (topology.map_values(axis) for axis in zip(*points, strict=True))
            for rows, p, q in zip(samples, ps, qs, strict=True):
                rows.append((p, q))
        for item, rows in zip(stats, samples, strict=True):
            item.add(rows)
        states = [path.samples[-1].state for path in paths]
    return [s.report() for s in stats]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("feedback", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--minutes", type=int, required=True)
    args = parser.parse_args()
    raw = args.report.read_bytes()
    report = json.loads(raw)
    feedback = args.feedback.read_bytes()
    trial = json.loads(feedback)
    if (trial["report_sha256"] != sha256(raw).hexdigest() or not trial["joint"]
            or not trial["reduce_loss"] or not trial["runs"]
            or not 0 < args.minutes <= report["replayed_minutes"]):
        raise ValueError("feedback binding mismatch")
    h = args.report.with_suffix(".continuation.json").read_bytes()
    archive = args.report.with_suffix(".native-steps.jsonl.gz")
    with archive.open("rb") as stream:
        if (file_digest(stream, "sha256").hexdigest() != report["native_archive"]["sha256"]
                or sha256(h).hexdigest() != report["continuation_sha256"]):
            raise ValueError("mismatched native archive")
    header = ClusterSafetyEvidence.model_validate_json(h)
    with gzip.open(archive, "rb") as stream:
        records = [ClusterSafetyStep.model_validate_json(stream.readline()) for _ in range(args.minutes)]
    hashes = {n: sha256(Path(__file__).with_name(n + ".py").read_bytes()).hexdigest()
              for n in ("transfer_svg_allocator", "screen_tie_transfer", "radial_transfer",
                        "continuous_supply", "audit_cluster_native_pcc", "feedback_tie_svg",
                        "audit_transfer_supply")}
    if (hashes["feedback_tie_svg"] != trial["experiment_sha256"]
            or any(hashes[k] != v for k, v in trial["dependencies"].items())):
        raise ValueError("changed feedback implementation")
    runs = {}
    for name, run in trial["runs"].items():
        runs[name] = audit(header, records, name, run)
        print(name, [r["seconds"] for r in runs[name]], flush=True)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(dict(scope="hypothetical_piecewise_affine_supply", minutes=args.minutes,
                       source_sha256=source_digest(), dependencies=hashes,
                       report_sha256=sha256(raw).hexdigest(), feedback_sha256=sha256(feedback).hexdigest(),
                       runs=runs), stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
