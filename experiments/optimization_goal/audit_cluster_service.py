"""Independently integrate a calibrated ordinary-service opening window."""

import argparse
import json
from dataclasses import replace
from gzip import GzipFile
from hashlib import file_digest, sha256
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from oilfield_energy.bootstrap.adapters.cluster_fleet_inputs import prepare_cluster_start
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import DailyLineMeter, metered_receiving_branches
from oilfield_energy.modules.studies.contracts import SecondInputPolicy
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain, combine_objectives
from oilfield_energy.workflows.cluster_execution.contracts import (
    ClusterObjectiveMetrics,
    ClusterSafetyDomain,
    ClusterSafetyStep,
)
from oilfield_energy.workflows.simulation.api import meter_cluster_minute
from oilfield_energy.workflows.research_case.contracts_fleet import FleetNetworkObjective
from tools.measure_yanan_cluster_objectives import prepare_yanan_objective_case, yanan_line_meter_points

from .audit_cluster_incomers import ArchiveStream
from .audit_cluster_native_pcc import audit_native_pcc


def rebuild_prefix(report, inputs):
    count = report["replayed_minutes"]
    # A short study holds its last published sample. A full-day slice would
    # instead interpolate toward the next quarter-hour outside the request.
    periods = report["request"]["steps"]
    prefix = []
    digest = sha256()
    for name, profile in inputs.profiles:
        study = profile.study
        if count != periods * study.step_minutes or periods > study.periods:
            raise ValueError("mismatched request clock")
        clipped = study.model_copy(update={
            **{key: getattr(study, key)[:periods] for key in ("p_load_mw", "q_load_mvar", "purchase_price")},
            **{key: tuple(d.model_copy(update={"available_mw": d.available_mw[:periods]}) for d in getattr(study, key))
               for key in ("wind", "pv")},
        })
        if report.get("restore_storage", False):
            if any(device.terminal_mwh is not None for device in study.storage):
                raise ValueError("cannot override an existing storage target")
            clipped = clipped.model_copy(update={
                "storage": tuple(device.model_copy(update={"terminal_mwh": device.initial_mwh}) for device in study.storage),
                "terminal_energy_tolerance_mwh": min(1e-6, study.terminal_energy_tolerance_mwh),
            })
        digest.update(clipped.model_dump_json().encode())
        member = replace(profile, study=clipped)
        if report.get("restore_storage", False):
            if profile.storage_energy_events:
                raise ValueError("cannot replace existing events")
            member = replace(member, storage_energy_events=None)
        prefix.append((name, member))
    if digest.hexdigest() != report["study_prefix_sha256"]:
        raise ValueError("prefix does not match frozen physical inputs")
    prepared = prepare_cluster_start(
        tuple(prefix), import_limit_mw=inputs.import_limit_mw, min_power_factor=inputs.min_power_factor,
        storage_enabled=True, solver_seconds=report["request"]["solver"]["time_limit_seconds"],
        external_policy=SecondInputPolicy(), startup_generation_fraction=inputs.startup_generation_fraction,
        backup_mode=inputs.backup_mode, network_objective=FleetNetworkObjective.model_validate(report["objective"]),
    )
    studies = {name: profile.study for name, profile in prefix}
    return prepared, studies


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.report.read_bytes()
    report = json.loads(raw)
    archive = args.report.with_suffix(".safety.json")
    reader = cast(ArchiveStream, import_module("ijson"))
    with archive.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != report["safety_sha256"]:
            raise ValueError("service archive digest differs")
        stream.seek(0)
        domain = ClusterSafetyDomain.model_validate(next(reader.items(stream, "domain", use_float=True)))
    frozen, inputs, _ = prepare_yanan_objective_case(Path("artifacts/research-versions"), SecondInputPolicy())
    count = report["replayed_minutes"]
    if (
        frozen.revision != report["case_sha256"] or report["failure"]
        or count != report["outcomes"]["metered_minutes"] or count != report["outcomes"]["requested_minutes"]
        or domain.context_id != bind_cluster_domain(domain).context_id
        or (domain.import_limit_mw, domain.pf_target) != (inputs.import_limit_mw, inputs.min_power_factor)
    ):
        raise ValueError("incomplete or mismatched service evidence")
    prepared, studies = rebuild_prefix(report, inputs)
    if domain.energy_targets != prepared.domain.energy_targets:
        raise ValueError("terminal inventory task differs from the frozen inputs")
    terminal = {}
    meters = {}
    minima: dict[str, dict[int, float]] = {}
    for region, full, identity in zip(domain.regions, prepared.domain.regions, prepared.identities, strict=True):
        key = region.region
        study = studies[key]
        lines = yanan_line_meter_points(key, study.daily_power_factor_lines)
        if (
            (key, region.network, region.devices) != (full.region, full.network, full.devices)
            or region.forecasts != full.forecasts[:count]
            or region.required_receiving_branches != metered_receiving_branches(region.network, identity.branch_ids, lines)
            or not region.required_receiving_branches
        ):
            raise ValueError(f"service region differs from frozen study at {key}")
        meters[key] = DailyLineMeter(lines, region.network, identity.branch_ids, study.start, len(full.forecasts))
        minima[key] = {}
    metrics = []
    adopted = []

    def measure(row: ClusterSafetyStep) -> None:
        if row.minute == 0 and row.before != tuple(region.initial for region in domain.regions):
            raise ValueError("unexpected opening state")
        if row.minute == count - 1:
            for region, state in zip(domain.regions, row.after, strict=True):
                for device in studies[region.region].storage:
                    final = state.storage_energy_mwh[device.id]
                    if report.get("restore_storage", False) and (
                        region.initial.storage_energy_mwh[device.id] != device.initial_mwh
                        or abs(final - device.initial_mwh) > studies[region.region].terminal_energy_tolerance_mwh
                    ):
                        raise ValueError(f"final inventory mismatch for {device.id}")
                    terminal[f"{region.region}/{device.id}"] = final
        for region, trace in zip(domain.regions, row.simulation, strict=True):
            values = minima[region.region]
            for branch in region.required_receiving_branches:
                lower = (trace.feeder_receiving_lower_mw or {}).get(branch)
                if lower is None or lower < 0:
                    raise ValueError("unproven receiving branch")
                values[branch] = min(values.get(branch, lower), lower)
        if row.source == "economic":
            adopted.append(row.minute)
        metrics.append(meter_cluster_minute(row, domain.regions, studies, line_meters=meters))

    with TemporaryDirectory(dir=args.output.parent) as folder:
        journal = Path(folder) / "minutes.gz"
        with archive.open("rb") as stream, GzipFile(filename=journal, mode="wb", compresslevel=1) as target:
            for step in reader.items(stream, "steps.item", use_float=True):
                target.write(ClusterSafetyStep.model_validate(step).model_dump_json().encode() + b"\n")
        check = audit_native_pcc(journal, domain, count, on_step=measure)
    if (
        combine_objectives(metrics) != ClusterObjectiveMetrics.model_validate(report["outcomes"]["sampled"])
        or len(adopted) != report["outcomes"]["adopted_minutes"]
        or json.loads(json.dumps(minima)) != report["receiving_minimum_mw"]
    ):
        raise ValueError("service objectives, adoption or receiving bounds do not reproduce")
    with args.output.open("x", encoding="utf8") as stream:
        json.dump({
            "scope": "ordinary_service_opening_window", "minutes": count,
            "report_sha256": sha256(raw).hexdigest(), "source_sha256": source_digest(),
            "experiment_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "terminal_energy_mwh": terminal,
            "economic_minutes": adopted, "receiving_minimum_mw": minima, **check,
            "regional_line_metering": {key: meter.result().model_dump(mode="json") for key, meter in meters.items()},
        }, stream, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
