"""Reprove retained commands from the certified end of a redispatch window."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from oilfield_energy.modules.power_flow.api import receiving_active_lower_bounds
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    certify_cluster_finite_step,
    cluster_continuation_box_at,
    cluster_nodal_demands,
    verify_cluster_continuation,
)
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterContinuation,
    ClusterSafetyDomain,
)
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case

from .cluster_bridge_source import read_bridge_window
from .replay_cluster_bridge import scoped_domain


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("bridge_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--case", default="adaptive")
    parser.add_argument("--catalog", type=Path, default=Path("artifacts/research-versions"))
    parser.add_argument("--minutes", type=int)
    parser.add_argument("--audit-shaji-incomers", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    if args.minutes is not None and args.minutes < 1:
        parser.error("the requested suffix must cover at least one minute")

    report_bytes = args.bridge_report.read_bytes()
    report = json.loads(report_bytes)
    bridge = report["cases"][args.case]
    bridge_raw = args.bridge_report.with_name(bridge["scoped_plan_file"]).read_bytes()
    if sha256(bridge_raw).hexdigest() != bridge["scoped_plan_sha256"]:
        raise ValueError("bridge plan differs from the named verification report")
    evidence = json.loads(bridge_raw)
    plan = ClusterContinuation.model_validate(evidence["continuation"])
    local = ClusterSafetyDomain.model_validate(evidence["domain"])
    verify_cluster_continuation(local, plan)

    start, first_suffix = map(int, report["window"])
    opening = cluster_continuation_box_at(plan, first_suffix - start)
    frozen, _, prepared = prepare_yanan_objective_case(
        args.catalog, SecondInputPolicy(step_seconds=1)
    )
    source = bind_cluster_domain(prepared.domain)
    historical = bind_cluster_domain(
        source.model_copy(
            update={"policy": source.policy.model_copy(update={"finite_affine_ac": False})}
        )
    )
    day_end = len(source.regions[0].forecasts)
    end = day_end if args.minutes is None else min(day_end, first_suffix + args.minutes)
    original = read_bridge_window(args.archive, first_suffix, end, streamed=True)
    if (
        original.proof_context_id != historical.context_id
        or original.proof_stop != day_end
        or original.proof_sha256 != report["original_proof_sha256"]
        or frozen.revision != report["original_case_sha256"]
        or local.context_id != scoped_domain(source, start, first_suffix, plan.initial).context_id
    ):
        raise ValueError("redispatch and retained suffix do not use the same frozen inputs")
    suffix = scoped_domain(source, first_suffix, end, opening)
    shaji_axis = next(i for i, r in enumerate(suffix.regions) if r.region == "SHAJI")
    region = suffix.regions[shaji_axis]
    incomers = {
        index: name
        for index, (branch, name) in enumerate(
            zip(region.network.branches, prepared.identities[shaji_axis].branch_ids, strict=True)
        )
        if branch.parent == region.network.slack
    }
    lower_by_branch: dict[str, list[float]] = {name: [] for name in incomers.values()}
    current = opening
    digest = sha256()
    certified = 0
    failure: str | None = None
    for minute in range(end - first_suffix):
        command = original.commands[minute]
        try:
            proof = certify_cluster_finite_step(suffix, current, command, minute)
        except ValueError as exc:
            failure = str(exc)
            break
        if args.audit_shaji_incomers:
            forecast = region.forecasts[minute]
            start_p, _ = cluster_nodal_demands(region, current[shaji_axis], forecast)
            end_p, _ = cluster_nodal_demands(region, proof.endpoints[shaji_axis], forecast)
            lower = receiving_active_lower_bounds(
                region.network,
                start_p,
                end_p,
                proof.networks[shaji_axis].branch_current_pu_bounds,
            )
            for index, branch in incomers.items():
                lower_by_branch[branch].append(lower[index])
        current = proof.endpoints
        digest.update(proof.model_dump_json().encode("utf-8"))
        certified += 1
        if certified % 60 == 0:
            print(f"Certified {certified}/{end - first_suffix} suffix minutes", flush=True)
    result = {
        "scope": "retained_cluster_suffix_recertified_from_bridge_forecast",
        "bridge_report_sha256": sha256(report_bytes).hexdigest(),
        "bridge_plan_sha256": bridge["scoped_plan_sha256"],
        "original_proof_sha256": original.proof_sha256,
        "original_case_sha256": frozen.revision,
        "code_sha256": frozen.code_sha256,
        "runtime": frozen.runtime_versions,
        "suffix_context_id": suffix.context_id,
        "window": [first_suffix, end],
        "forecast_certified_minutes": certified,
        "first_unproven_minute": first_suffix + certified if failure is not None else None,
        "failure": failure,
        "certified_paths_sha256": digest.hexdigest(),
        **(
            {
                "shaji_incomer_forecast": {
                    branch: {
                        "minimum_receiving_mw_lower": min(bounds) if bounds else None,
                        "unproven_minutes": [
                            first_suffix + offset
                            for offset, bound in enumerate(bounds)
                            if bound < 0
                        ],
                    }
                    for branch, bounds in lower_by_branch.items()
                }
            }
            if args.audit_shaji_incomers
            else {}
        ),
    }
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
