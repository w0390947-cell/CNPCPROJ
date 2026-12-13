"""Reconcile nonoverlapping native renewable corrections to the frozen day bill."""

import argparse
import json
from hashlib import sha256
from math import fsum, isclose
from pathlib import Path

from .verified_renewable_replays import load_verified_renewable_day


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("current_archive", type=Path)
    parser.add_argument("reference_bill", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("replays", nargs="+", type=Path)
    parser.add_argument("--matched-input", type=Path, help="saved matched replay input directory")
    args = parser.parse_args()

    baseline_raw = args.current_archive.read_bytes()
    baseline = json.loads(baseline_raw)["execution_bill"]
    reference_raw = args.reference_bill.read_bytes()
    reference = json.loads(reference_raw)
    bill = reference["point_bill"]
    count: int = bill["requested_minutes"]
    if (
        count != 1440
        or bill["metered_minutes"] != count
        or baseline["metered_minutes"] != count
        or reference["capability_interventions"] != 0
        or reference["network"]["sample_seconds"] != 1
    ):
        raise ValueError("both bills must cover the full frozen day and the reference device path")

    current_mwh: float = baseline["full_period_purchased_mwh"]
    reference_mwh: float = bill["full_period_purchased_mwh"]
    request_sha: str | None = reference.get("request_sha256")
    context_sha: str | None = None
    if args.matched_input is not None:
        matched: Path = args.matched_input
        context_raw = (matched / "context.json").read_bytes()
        context = json.loads(context_raw)
        matched_case_sha = sha256((matched / "case.json").read_bytes()).hexdigest()
        matched_request_sha = sha256((matched / "submission.json").read_bytes()).hexdigest()
        if (
            context["archive_run_sha256"] != sha256(baseline_raw).hexdigest()
            or context["minutes"] != [0, count]
            or context["identical_left_samples"] != count * 60
            or matched_case_sha != reference["case_sha256"]
            or request_sha is not None
            and request_sha != matched_request_sha
            or not isclose(
                context["baseline_window_purchased_mwh"], current_mwh, rel_tol=0, abs_tol=1e-9
            )
        ):
            raise ValueError("day bills differ from the saved matched replay inputs")
        request_sha = matched_request_sha
        context_sha = sha256(context_raw).hexdigest()
    replay = load_verified_renewable_day(
        tuple(args.replays),
        plan_sha256=reference["plan_sha256"],
        case_sha256=reference["case_sha256"],
        request_sha256=request_sha,
        count=count,
    )
    reduction = fsum(row.point_purchase_reduction_mwh for row in replay.packets)
    corrected_mwh = reference_mwh - reduction
    reference_totals = tuple(
        row.reference_purchase_mwh
        for row in replay.packets
        if row.reference_purchase_mwh is not None
    )
    corrected_totals = tuple(
        row.corrected_purchase_mwh
        for row in replay.packets
        if row.corrected_purchase_mwh is not None
    )
    if reference_totals and (
        len(reference_totals) != len(replay.packets)
        or not isclose(fsum(reference_totals), reference_mwh, rel_tol=0, abs_tol=1e-9)
        or not isclose(fsum(corrected_totals), corrected_mwh, rel_tol=0, abs_tol=1e-9)
    ):
        raise ValueError("observed packet purchases differ from the frozen day bill")
    report = {
        "scope": "paired_native_ac_renewable_corrections_on_matched_day_reference",
        "current_archive_sha256": sha256(baseline_raw).hexdigest(),
        "reference_bill_sha256": sha256(reference_raw).hexdigest(),
        "replays_sha256": replay.replay_sha256,
        "plan_sha256": reference["plan_sha256"],
        "case_sha256": reference["case_sha256"],
        **({"request_sha256": request_sha} if request_sha is not None else {}),
        "certified_native_intervals": count * 60,
        "receiving_lower_mw": replay.receiving_lower_mw,
        "current_purchased_mwh": current_mwh,
        "reference_purchased_mwh": reference_mwh,
        "paired_correction_savings_mwh": reduction,
        "corrected_purchased_mwh": corrected_mwh,
        "reduction_share_from_current": 1 - corrected_mwh / current_mwh,
        "remaining_to_ten_percent_mwh": max(0.0, corrected_mwh - 0.9 * current_mwh),
        "reference_storage_terminal_mwh": reference["terminal_storage_mwh"],
        **({"matched_context_sha256": context_sha} if context_sha is not None else {}),
        **({"reconciled_observed_packet_purchases": True} if reference_totals else {}),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, allow_nan=False, indent=2)


if __name__ == "__main__":
    main()
