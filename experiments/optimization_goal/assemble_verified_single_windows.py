"""Assemble a full-day candidate from certified nonoverlapping window changes."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from oilfield_energy.modules.resources.contracts import TubeCommand
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("evidence", type=Path, nargs="+")
    parser.add_argument(
        "--include-forecast-windows",
        action="store_true",
        help="include candidates with a window forecast certificate for subsequent native replay",
    )
    args = parser.parse_args()
    base_raw = args.plan.read_bytes()
    original = json.loads(base_raw)
    parent = sha256(base_raw).hexdigest()
    domain = UnifiedDomain.model_validate(original["domain"])
    backup = domain.finite_backup
    if backup is None:
        raise ValueError("the original plan has no finite continuation")
    commands = list(backup.commands)
    changes: set[int] = set()
    applied: list[dict[str, object]] = []
    for path in args.evidence:
        raw = path.read_bytes()
        evidence = json.loads(raw)
        forecast_only = evidence["scope"] == "certified_forecast_window_redispatch"
        if evidence["plan_sha256"] != parent or not (
            evidence["scope"] == "matched_short_window_open_loop_redispatch"
            or (forecast_only and args.include_forecast_windows)
        ):
            raise ValueError("window evidence belongs to another plan or proof scope")
        kinds = {"wind", "pv"}
        if evidence.get("allow_storage_redistribution", False) is True:
            kinds.add("storage")
        for record in evidence["windows"]:
            if forecast_only:
                rows = record.get("forecast_candidate_commands")
            else:
                if record["selected"] is not True:
                    continue
                rows = record["candidate_commands"]
            if rows is None:
                continue
            start, stop = record["window"]
            proposed = tuple(TubeCommand.model_validate(row) for row in rows)
            if (
                not 0 <= start < stop <= len(commands)
                or len(proposed) != stop - start
                or record["candidate_forecast"]["certified_receiving"] is not True
            ):
                raise ValueError(f"window {start}–{stop} lacks complete forecast evidence")
            if not forecast_only:
                native = record["candidate_execution"]
                if (
                    record["terminal_matches"] is not True
                    or native["receiving_certified"] is not True
                    or native["intervals"] != 60 * (stop - start)
                    or native["interventions"] != 0
                    or record["purchased_mwh_reduction"] <= 0
                ):
                    raise ValueError(f"window {start}–{stop} lacks complete paired evidence")
            if changes.intersection(range(start, stop)):
                raise ValueError("verified windows overlap")
            for minute, command in enumerate(proposed, start=start):
                previous = commands[minute]
                if command.q_mvar != previous.q_mvar or any(
                    a != b and device.kind not in kinds
                    for device, a, b in zip(
                        domain.devices.resources, previous.p_mw, command.p_mw, strict=True
                    )
                ):
                    raise ValueError(
                        "verified window changes a device outside its active-power scope"
                    )
                commands[minute] = command
            changes.update(range(start, stop))
            applied.append(
                {
                    "window": [start, stop],
                    "evidence_sha256": sha256(raw).hexdigest(),
                    "window_proof_scope": evidence["scope"],
                }
            )
    if not applied:
        raise ValueError("no verified windows were selected")
    original["domain"]["finite_backup"]["commands"] = [
        row.model_dump(mode="json") for row in commands
    ]
    UnifiedDomain.model_validate(original["domain"])
    original["short_window_redispatch"] = {"parent_plan_sha256": parent, "windows": applied}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(original, stream, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
