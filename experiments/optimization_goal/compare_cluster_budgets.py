"""Compare two verified rolling windows with identical initial schedules and weather."""

import argparse
import gzip
import json
from hashlib import sha256
from math import fsum
from pathlib import Path

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.workflows.cluster_execution.api import observe_objectives
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterSafetyEvidence,
    ClusterSafetyStep,
)


def verified(path):
    raw = path.read_bytes()
    info = json.loads(raw)
    audit = path.with_name(path.stem + "-audit.json").read_bytes()
    proof = json.loads(audit)
    data = path.with_suffix(".continuation.json").read_bytes()
    trace = path.with_name(info["native_archive"]["file"]).read_bytes()
    n = info["minutes"][1] - info["minutes"][0]
    if (
        sha256(raw).hexdigest() != proof["rolling_report_sha256"]
        or sha256(trace).hexdigest() != proof["archive_sha256"]
        or sha256(data).hexdigest() != info["continuation_sha256"]
        or info["source_sha256"] != source_digest()
        or proof["objective_metrics"] != info["actual"]
        or info["replayed_minutes"] != n
        or proof["metered_minutes"] != n
    ):
        raise ValueError("archive binding mismatch")
    header = ClusterSafetyEvidence.model_validate_json(data)
    steps = [
        ClusterSafetyStep.model_validate_json(line)
        for line in gzip.decompress(trace).splitlines()
    ]
    if len(steps) != n or any(s.minute != i for i, s in enumerate(steps)):
        raise ValueError("incomplete journal")
    return header, steps, info, sha256(audit).hexdigest()


def readings(region, trace):
    return [
        observe_objectives(
            region.network,
            region.devices,
            x.load_p_mw,
            x.load_q_mvar,
            d.state.p_mw,
            d.state.q_mvar,
        )
        for x, d in zip(
            trace.external.samples[:-1], trace.device.samples[:-1], strict=True
        )
    ]


def compare(a, b, *, vary_horizon=False):
    old, left, ref, h1 = verified(a)
    new, right, run, h2 = verified(b)
    domain = old.domain
    retained = old.initial_continuation
    if vary_horizon:
        # The context digest binds the policy. Compare every other physical
        # input and every retained command and proof, including terminal data.
        if (
            ref["budget_source"] != run["budget_source"]
            or ref["budget_pu2"] != run["budget_pu2"]
            or retained is None
            or new.initial_continuation is None
            or retained.context_id != old.domain.context_id
            or new.initial_continuation.context_id != new.domain.context_id
            or old.domain.policy.loss_recovery_minutes != ref["loss_recovery_minutes"]
            or new.domain.policy.loss_recovery_minutes != run["loss_recovery_minutes"]
        ):
            raise ValueError("incompatible scoring policies or continuation context")
        policy = domain.policy.model_copy(
            update={"loss_recovery_minutes": run["loss_recovery_minutes"]}
        )
        domain = domain.model_copy(
            update={"policy": policy, "context_id": new.domain.context_id}
        )
        retained = retained.model_copy(update={"context_id": new.domain.context_id})
    if (
        any(
            ref[k] != run[k]
            for k in (
                "case_sha256",
                "source_sha256",
                "input_sha256",
                "minutes",
                "baseline",
                "solver_seconds",
                "group_native_ac",
                "experiment_sha256",
            )
        )
        or domain != new.domain
        or retained != new.initial_continuation
        or (
            not vary_horizon
            and ref["loss_recovery_minutes"] != run["loss_recovery_minutes"]
        )
    ):
        raise ValueError("different inputs or safety domain")
    regions = {}
    per_minute = []
    for step in left:
        per_minute.append(
            dict(
                minute=step.minute + ref["minutes"][0],
                loss_mwh=0.0,
                import_mwh=0.0,
                deviation_area=0.0,
                max_q_difference_mvar=0.0,
                max_p_difference_mw=0.0,
            )
        )
    for i, r in enumerate(old.domain.regions):
        effects = []
        actions = {}
        for s, t in zip(left, right, strict=True):
            x, y = s.simulation[i], t.simulation[i]
            if x.external != y.external or s.observed[i] != t.observed[i]:
                raise ValueError("weather or opening observations differ")
            if s.commands[i] != t.commands[i]:
                edits = {}
                for j, device in enumerate(r.devices.resources):
                    dp = t.commands[i].p_mw[j] - s.commands[i].p_mw[j]
                    dq = t.commands[i].q_mvar[j] - s.commands[i].q_mvar[j]
                    if dp or dq:
                        edits[device.resource_id] = dict(kind=device.kind, dp=dp, dq=dq)
                actions[s.minute + ref["minutes"][0]] = edits
            if x.device.samples == y.device.samples:
                continue
            stats = per_minute[s.minute]
            for axis, key in (
                ("p_mw", "max_p_difference_mw"),
                ("q_mvar", "max_q_difference_mvar"),
            ):
                stats[key] = max(
                    stats[key],
                    *(
                        abs(a - b)
                        for a, b in zip(
                            getattr(s.after[i], axis),
                            getattr(t.after[i], axis),
                            strict=True,
                        )
                    ),
                )
            start = len(effects)
            for u, v in zip(readings(r, x), readings(r, y), strict=True):
                effects.append(
                    (
                        v.import_mw - u.import_mw,
                        v.loss_mw - u.loss_mw,
                        v.deviation_pu2 - u.deviation_pu2,
                        v.storage_throughput_mw - u.storage_throughput_mw,
                    )
                )
            for idx, key in enumerate(("import_mwh", "loss_mwh", "deviation_area")):
                stats[key] += fsum(row[idx] for row in effects[start:]) / 3600

        def total(index):
            return fsum(row[index] for row in effects) / 3600

        regions[r.region] = dict(
            commands=actions,
            import_delta_mwh=total(0),
            loss_delta_mwh=total(1),
            deviation_area_delta=total(2),
            throughput_delta_mwh=total(3),
            same_end=left[-1].after[i] == right[-1].after[i],
        )
    delta = {k: value - ref["actual"][k] for k, value in run["actual"].items()}
    if (
        abs(
            fsum(v["loss_delta_mwh"] for v in regions.values())
            - delta["active_loss_mwh"]
        )
        > 1e-10
        or abs(
            fsum(v["deviation_area_delta"] for v in regions.values())
            / run["actual"]["bus_hours"]
            - delta["mean_voltage_deviation_pu2"]
        )
        > 1e-10
    ):
        raise ValueError("regional deltas do not explain the joint results")
    return dict(
        scope="same_inputs_actual_paired_regional_deltas",
        minutes=ref["minutes"],
        audits=[h1, h2],
        scoring_minutes=[ref["loss_recovery_minutes"], run["loss_recovery_minutes"]],
        regions=regions,
        minute_deltas=per_minute,
        bus_count=ref["actual"]["bus_hours"] * 60 / len(per_minute),
        delta=delta,
        source=source_digest(),
        script=sha256(Path(__file__).read_bytes()).hexdigest(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vary-horizon", action="store_true")
    for name in ("old", "new", "out"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    data = compare(args.old, args.new, vary_horizon=args.vary_horizon)
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
