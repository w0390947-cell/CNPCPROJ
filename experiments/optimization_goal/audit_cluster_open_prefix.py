"""Meter a closed copy of full minutes from a growing cluster journal."""

import argparse
import gzip
import json
from hashlib import file_digest, sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import DailyLineMeter, metered_receiving_branches
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import combine_objectives
from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyStep
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case, yanan_line_meter_points

from .audit_cluster_native_pcc import audit_native_pcc
from .replay_cluster_bridge import scoped_domain


def copy_minutes(source, snapshot, minutes):
    if minutes <= 0:
        raise ValueError("positive prefix required")
    decoded = sha256()
    with gzip.open(source, "rb") as stream, gzip.open(snapshot, "xb", compresslevel=1) as target:
        for minute in range(minutes):
            row = stream.readline()
            if not row.endswith(b"\n"):
                raise ValueError(f"incomplete minute {minute}")
            decoded.update(row)
            target.write(row)
    with gzip.open(snapshot, "rb") as stream:
        if decoded.digest() != file_digest(stream, "sha256").digest():
            raise ValueError("changed snapshot contents")
    return decoded.hexdigest()


def audit(args):
    frozen, profiles, prepared = prepare_yanan_objective_case(args.catalog, SecondInputPolicy())
    full = prepared.domain
    day = len(full.regions[0].forecasts)
    if not 0 < args.minutes < day:
        raise ValueError("use completed-day audit for full archives")
    policy = full.policy.model_copy(update={"loss_recovery_minutes": args.recovery})
    if args.group_native_ac:
        if not hasattr(policy, "group_native_ac"):
            raise ValueError("producer does not support grouped AC")
        policy = policy.model_copy(update={"group_native_ac": True})
    initial = tuple(point_box(region.initial) for region in full.regions)
    domain = scoped_domain(full.model_copy(update={"policy": policy}), 0, day, initial)
    studies = {name: profile.study for name, profile in profiles.profiles}
    meters, minima = {}, {}
    for region, identity in zip(domain.regions, prepared.identities, strict=True):
        study = studies[region.region]
        points = yanan_line_meter_points(region.region, study.daily_power_factor_lines)
        required = metered_receiving_branches(region.network, identity.branch_ids, points)
        if not required or required != region.required_receiving_branches:
            raise ValueError("unexpected metering scope")
        meters[region.region] = DailyLineMeter(points, region.network, identity.branch_ids, study.start, day)
        minima[region.region] = {}
    snapshot = args.output.with_suffix(".snapshot.jsonl.gz")
    if snapshot.exists():
        with gzip.open(snapshot, "rb") as stream:
            decoded = file_digest(stream, "sha256").hexdigest()
        with gzip.open(args.archive, "rb") as stream:
            check = sha256()
            for _ in range(args.minutes):
                check.update(stream.readline())
            if check.hexdigest() != decoded:
                raise ValueError("snapshot no longer matches the requested prefix")
    else:
        decoded = copy_minutes(args.archive, snapshot, args.minutes)
    print("Verified copied prefix", decoded, flush=True)
    current, baseline, economic = [], [], []
    inventory = {}
    changed_storage_minutes = []
    digest = sha256()
    prior = None
    with gzip.open(args.reference, "rb") as comparison:
        def meter(step):
            nonlocal prior
            k = step.minute
            raw = comparison.readline()
            digest.update(raw)
            other = ClusterSafetyStep.model_validate_json(raw)
            if (other.minute != k or (prior is not None and prior != other.before)
                    or other.external_continuation != "certified" or other.external_failure):
                raise ValueError(f"reference discontinuity at {k}")
            observed, external = prepared.observe(k), prepared.external(k)
            for record in (step, other):
                if (record.observed != observed or tuple(t.external for t in record.simulation) != external
                        or (not k and tuple(point_box(s) for s in record.before) != initial)):
                    raise ValueError(f"forecast, opening or external samples differ at {k}")
            prior = other.after
            changed = False
            for region, planned, actual in zip(domain.regions, other.after, step.after, strict=True):
                if planned.storage_energy_mwh.keys() != actual.storage_energy_mwh.keys():
                    raise ValueError("storage identity mismatch")
                for name, value in actual.storage_energy_mwh.items():
                    delta = value - planned.storage_energy_mwh[name]
                    changed |= delta != 0
                    row = inventory.setdefault(region.region, {}).setdefault(name, {"max_abs_delta_mwh": 0.0})
                    row.update(last_delta_mwh=delta, max_abs_delta_mwh=max(row["max_abs_delta_mwh"], abs(delta)))
            if changed:
                changed_storage_minutes.append(k)
            for region, trace in zip(domain.regions, step.simulation, strict=True):
                proof = trace.feeder_receiving_lower_mw or {}
                for line in region.required_receiving_branches:
                    if line not in proof or proof[line] < 0:
                        raise ValueError(f"unproven direction {region.region} {line} at {k}")
                    values = minima[region.region]
                    values[line] = min(proof[line], values.get(line, proof[line]))
            if step.source == "economic":
                economic.append(k)
            current.append(meter_cluster_minute(step, domain.regions, studies, line_meters=meters))
            baseline.append(meter_cluster_minute(other, domain.regions, studies))
            if len(current) % 15 == 0:
                print(f"Paired {len(current)} / {args.minutes} minutes", flush=True)

        power = audit_native_pcc(snapshot, domain, args.minutes, on_step=meter)
    return dict(scope="matched_open_prefix_metering_not_full_day_or_independent_controller_replay",
                source_sha256=source_digest(), case_sha256=frozen.revision, minutes=args.minutes,
                context=domain.context_id, loss_recovery_minutes=args.recovery,
                group_native_ac=getattr(policy, "group_native_ac", False),
                storage_minute_ends=inventory, changed_storage_minutes=changed_storage_minutes,
                snapshot_decoded_sha256=decoded, reference_decoded_sha256=digest.hexdigest(),
                economic_minutes=economic, minimum_receiving_mw=minima,
                reference=combine_objectives(baseline).model_dump(mode="json"),
                actual=combine_objectives(current).model_dump(mode="json"),
                lines={k: meter.result().model_dump(mode="json") for k, meter in meters.items()},
                scripts={p: sha256(Path(__file__).with_name(p + ".py").read_bytes()).hexdigest()
                         for p in ("audit_cluster_open_prefix", "audit_cluster_native_pcc", "replay_cluster_bridge")},
                **power)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("archive", "reference", "output"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--minutes", type=int, required=True)
    parser.add_argument("--recovery", type=int, required=True, choices=range(1, 11))
    parser.add_argument("--group-native-ac", action="store_true")
    options = parser.parse_args()
    if options.output.exists():
        raise FileExistsError(options.output)
    result = audit(options)
    with options.output.open("x", encoding="utf8") as dest:
        json.dump(result, dest, ensure_ascii=False, allow_nan=False, indent=2)
