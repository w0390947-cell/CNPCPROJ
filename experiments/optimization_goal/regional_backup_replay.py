"""Replay an experimental backup on a regional result's original native inputs."""

import json
from hashlib import file_digest, sha256
from itertools import islice
from pathlib import Path
from typing import cast

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.control.contracts import PlantInputs
from oilfield_energy.modules.dispatch.highs import solve_segmented_renewable
from oilfield_energy.modules.power_flow.api import DailyLineMeter
from oilfield_energy.modules.resources.api import point_box
from oilfield_energy.modules.resources.contracts import MultiDeviceState
from oilfield_energy.modules.studies.contracts import ExternalCycle, SecondInputPolicy
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile
from oilfield_energy.workflows.single_execution.api import (
    execution_bill,
    finite_purchase_renewable_policy,
    meter_external_minute,
)
from oilfield_energy.workflows.single_execution.contracts import ExecutionBill, UnifiedDomain

from .audit_cluster_incomers import ArchiveStream
from .single_native_replay import SingleNativeReplay

_TRACE = "single_execution.unified.steps.item.simulation.external"


def replay_backup(
    result: Path, output: Path, parser: ArchiveStream,
    domain: UnifiedDomain, initial: MultiDeviceState, *, stop: int | None = None,
    use_renewable_feedback: bool = False,
) -> dict[str, object]:
    source = source_digest()
    replay_digest = sha256(Path(__file__).read_bytes()).hexdigest()

    def read(prefix: str) -> object:
        with result.open("rb") as stream:
            return next(parser.items(stream, prefix, use_float=True))

    rates, backup = domain.economic_rates, domain.finite_backup
    if rates is None or backup is None or not backup.required_receiving_branches:
        raise ValueError("native replay requires the original rates and receiving scope")
    expected = ExecutionBill.model_validate(read("execution_bill"))
    snapshot = read("single_execution.input_record.input_snapshot_json")
    if not isinstance(snapshot, str):
        raise ValueError("native result lacks its frozen study")
    study = SingleFleetProfile.model_validate(json.loads(snapshot)["study"])
    branches = cast(list[dict[str, str]], read("single_execution.initial_network.branches"))
    branch_ids = tuple(row["id"] for row in branches)
    minutes = study.step_minutes * study.periods
    if (len(backup.commands), expected.metered_minutes, expected.requested_minutes) != (minutes,) * 3:
        raise ValueError("candidate and reference must cover the frozen billing clock")
    stop = minutes if stop is None else stop
    if not 1 <= stop <= minutes:
        raise ValueError("native replay prefix exceeds the frozen clock")
    if output.exists():
        raise FileExistsError(output)
    renewable = None
    if use_renewable_feedback:
        forecast = PlantInputs.model_validate_json(json.dumps(read("single_execution.input_forecast")))
        availability = {device.id: device.available_mw for device in (*study.wind, *study.pv)}
        policy = SecondInputPolicy.model_validate(read(f"{_TRACE}.policy"))
        renewable = finite_purchase_renewable_policy(
            domain, forecast, availability, policy, solve_segmented_renewable,
        )
        if renewable is None:
            raise ValueError("the archived inputs do not support the installed renewable feedback")
        domain = domain.model_copy(update={"finite_purchase_dispatch": True})
    replay = SingleNativeReplay(domain, initial, output.with_suffix(".native-steps.jsonl.gz"), renewable)
    meter = DailyLineMeter(study.daily_power_factor_lines, domain.network, branch_ids, study.start, minutes)
    charges = []
    minimum = dict.fromkeys(backup.required_receiving_branches, float("inf"))
    reason = ""
    packets = revisions = 0
    with result.open("rb") as stream:
        for minute, raw in enumerate(islice(parser.items(stream, _TRACE, use_float=True), stop)):
            external = ExternalCycle.model_validate(raw)
            try:
                row = replay.advance(external)
                path = row.simulation
                receiving = (path.feeder_receiving_lower_mw or {}) if path else {}
                if (
                    row.step != minute or path is None
                    or row.external_continuation != "certified" or path.failure
                    or len(path.interval_certified) != 60 or not all(path.interval_certified)
                    or not minimum.keys() <= receiving.keys()
                    or any(receiving[index] < 0 for index in minimum)
                ):
                    raise ValueError(row.external_failure or (path.failure if path else "") or "continuous proof missing")
                backup.check_energy(minute + 1, point_box(row.after))
            except ValueError as exc:
                reason = f"minute {minute}: {exc}"
                break
            charges.append(meter_external_minute(
                domain.network, domain.devices, external, path.device,
                study.purchase_price[minute // study.step_minutes], rates.storage_throughput_cny_per_mwh,
                line_meter=meter,
            ))
            for index in minimum:
                minimum[index] = min(minimum[index], receiving[index])
            packets += int(row.renewable_packet_admission is not None)
            revisions += sum(decision.status == "adopted" for decision in row.renewable_revisions)
            if (minute + 1) % 120 == 0:
                print(f"Native candidate independently metered {minute + 1}/{stop} minutes", flush=True)

    coverage = len(charges)
    if coverage < stop and not reason:
        reason = "recorded native coverage ends early"
    bill = execution_bill(minutes, coverage, charges, comparison_inputs=expected.comparison_input_sha256)
    with result.open("rb") as stream:
        input_digest = file_digest(stream, "sha256").hexdigest()
    summary = {
        "scope": "experiment_candidate_backup_replay_with_original_native_inputs_and_rates",
        "input_result_sha256": input_digest, "domain_sha256": replay.domain_sha256,
        "source_sha256": source, "replay_sha256": replay_digest,
        "installed_renewable_feedback": use_renewable_feedback,
        "adopted_renewable_packets": packets, "adopted_renewable_revisions": revisions,
        "requested_prefix_minutes": stop, "covered_minutes": coverage, "failure": reason or None,
        "certified_native_intervals": 60 * coverage,
        "minimum_receiving_mw": {branch_ids[index]: value for index, value in minimum.items()} if coverage else {},
        "candidate_bill": bill.model_dump(mode="json"), "reference_bill": expected.model_dump(mode="json"),
        "daily_power_factor": meter.result().model_dump(mode="json"),
        "native_archive": replay.archive.manifest(),
    }
    with output.open("x", encoding="utf-8") as stream:
        json.dump(summary, stream, ensure_ascii=False, indent=2, allow_nan=False)
    return summary
