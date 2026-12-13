"""Compare finite backup planning heuristics on an archived regional input."""

import argparse
import json
from dataclasses import asdict, replace
from hashlib import file_digest, sha256
from importlib import import_module
from pathlib import Path
from typing import cast

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.dispatch.contracts import LinearDispatchInput
from oilfield_energy.modules.dispatch.highs import solve_linear_dispatch
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import (
    MultiDeviceModel,
    MultiDeviceState,
)
from oilfield_energy.workflows.single_execution.api import (
    audit_finite_forecast,
    build_linear_finite_backup,
)
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain

from .audit_cluster_incomers import ArchiveStream
from .regional_backup_replay import replay_backup


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("result", type=Path)
    args.add_argument("output", type=Path)
    args.add_argument("--scale", type=float, required=True)
    args.add_argument("--voltage-margin-scale", type=float, default=1)
    args.add_argument("--refine-renewable-apparent-power", action="store_true")
    args.add_argument("--native-output", type=Path, help="replay a certified candidate that strictly improves the forecast")
    args.add_argument("--native-prefix-minutes", type=int)
    args.add_argument("--installed-renewable-feedback", action="store_true")
    settings = args.parse_args()
    if not 0 < settings.scale <= 1 or not 0 <= settings.voltage_margin_scale <= 1:
        args.error("scales must be in (0, 1] for import and [0, 1] for candidate voltage margins")
    if settings.native_output is None and (
        settings.native_prefix_minutes is not None or settings.installed_renewable_feedback
    ):
        args.error("native replay options require a native output path")
    stream = cast(ArchiveStream, import_module("ijson"))
    source = source_digest()

    def read(field: str) -> object:
        with settings.result.open("rb") as archive:
            return next(stream.items(archive, f"single_execution.unified.{field}", use_float=True))

    domain = UnifiedDomain.model_validate(read("domain"))
    initial = MultiDeviceState.model_validate(read("initial"))
    backup = domain.finite_backup
    if (
        not isinstance(domain.devices, MultiDeviceModel) or domain.devices.storages
        or backup is None or not backup.required_receiving_branches or backup.receiving_planning_margin_mw is None
    ):
        raise ValueError("this comparison requires an archived finite strategy without storage and with scoped receiving")
    scope = backup.required_receiving_branches
    baseline = audit_finite_forecast(domain, point_box(initial), scope)
    print(f"Reference purchase bounds {baseline.purchase_mwh}", flush=True)
    floors = tuple((branch, backup.receiving_planning_margin_mw) for branch in scope)

    def solve(inputs: LinearDispatchInput):
        return solve_linear_dispatch(replace(
            inputs,
            candidate_voltage_margin_pu=inputs.candidate_voltage_margin_pu * settings.voltage_margin_scale,
            refine_renewable_apparent_power=settings.refine_renewable_apparent_power,
        ))

    try:
        candidate_domain = build_linear_finite_backup(
            domain, initial, backup.checkpoints, solve,
            preferred_headroom_scale=settings.scale,
            certified_receiving_floors=(floors,) * len(domain.forecasts),
        )
        candidate = audit_finite_forecast(candidate_domain, point_box(initial), scope)
        if any(branch.unproven_minutes for branch in candidate.receiving):
            raise ValueError("candidate lacks continuous receiving proof")
    except ValueError as error:
        candidate_domain = None
        comparison = {"status": "unproven", "reason": str(error)}
    else:
        comparison = {
            "status": "certified", "candidate": asdict(candidate),
            "purchase_upper_bound_improves": candidate.purchase_mwh.high < baseline.purchase_mwh.high,
            "strictly_better_forecast_purchase": candidate.purchase_mwh.high < baseline.purchase_mwh.low,
        }
    with settings.result.open("rb") as archive:
        input_sha256 = file_digest(archive, "sha256").hexdigest()
    if source_digest() != source:
        raise ValueError("source changed during the comparison")
    with settings.output.open("x", encoding="utf-8") as archive:
        json.dump({
            "scope": "archived_forecast_no_storage_regional_planning_reserve_comparison",
            "input_result_sha256": input_sha256, "source_sha256": source,
            "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "nominal_reserve_scale": settings.scale,
            "candidate_voltage_margin_scale": settings.voltage_margin_scale,
            "refined_renewable_apparent_power": settings.refine_renewable_apparent_power,
            "common_feeder_planning_floor_mw": backup.receiving_planning_margin_mw,
            "reference": asdict(baseline), **comparison,
        }, archive, default=lambda bounds: bounds.model_dump(mode="json"), ensure_ascii=False, indent=2, allow_nan=False)
    print(f"Planning comparison {comparison['status']}", flush=True)
    if (
        settings.native_output is not None and candidate_domain is not None
        and comparison.get("strictly_better_forecast_purchase")
    ):
        finite = candidate_domain.finite_backup
        if finite is None:
            raise ValueError("certified candidate lacks its backup schedule")
        replay_domain = candidate_domain.model_copy(update={
            "finite_backup": finite.model_copy(update={
                "required_receiving_branches": scope,
                "receiving_planning_margin_mw": backup.receiving_planning_margin_mw,
            }),
        })
        report = replay_backup(
            settings.result, settings.native_output, stream, replay_domain, initial,
            stop=settings.native_prefix_minutes, use_renewable_feedback=settings.installed_renewable_feedback,
        )
        print(f"Native replay metered {report['covered_minutes']} minutes", flush=True)
        if report["failure"]:
            raise ValueError(str(report["failure"]))


if __name__ == "__main__":
    main()
