"""Compare a complete matched single-grid run and independent metering with the frozen baseline."""

import argparse
import json
from hashlib import sha256
from math import isclose
from pathlib import Path


def compare(folder, original, binding, execution, audit):
    baseline = original["baseline_bill"]
    context_raw = (folder / "context.json").read_bytes()
    context = json.loads(context_raw)
    native = execution["native_continuation"]
    bill = audit["point_bill"]
    count = baseline["requested_minutes"]
    signatures = binding["sha256"]
    if (
        count != 1440 or context["minutes"] != [0, count] or context["identical_left_samples"] != count * 60
        or original["context_sha256"] != sha256(context_raw).hexdigest()
        or context["archive_run_sha256"] != original["baseline_artifact_sha256"]
        or context["baseline_window_purchased_mwh"] != baseline["full_period_purchased_mwh"]
        or not isclose(context["baseline_window_charge_cny"], baseline["full_period_cost_cny"], rel_tol=1e-12)
        or binding["identical_commands"] != count
        or execution["code_sha256"] != binding["selector_source_sha256"]
        or not execution["plan_sha256"] == audit["plan_sha256"] == signatures["archived_plan"]
    ):
        raise ValueError("the baseline, frozen inputs and selected plan do not agree")
    for source, field in (("case", "case"), ("request", "submission")):
        digest = sha256((folder / (field + ".json")).read_bytes()).hexdigest()
        if not signatures[source] == digest == audit[source + "_sha256"] == execution[source + "_sha256"]:
            raise ValueError(f"unmatched {source}")
    if (
        execution["scope"] != "native_second_installed_purchase_closed_loop"
        or audit["scope"] != "recorded_native_ac_archive"
        or native["archive"]["sha256"] != audit["archive_sha256"]
        or native["archive"]["records"] != count or audit["matched_external_minutes"] != count
        or native["certified_intervals"] != count * 60 or audit["recorded_certified_intervals"] != count * 60
        or audit["lines"] != execution["lines"] or execution["point_bill"] != bill
        or any(b[key] != count for b in (baseline, bill)
               for key in ("requested_minutes", "completed_minutes", "metered_minutes"))
        or execution["terminal_storage_mwh"] != audit["last_state"]["storage_energy_mwh"]
        or len(audit["completed_energy_tasks_mwh"]) != binding["identical_storage_tasks"]
    ):
        raise ValueError("native archive, complete billing and independent metering do not agree")
    required = binding["required_receiving_branches"]
    if not required or required != audit["required_receiving_branches"] or any(
        audit["native_ac_receiving_covered_minutes"].get(str(k)) != count for k in required
    ):
        raise ValueError("missing line coverage")
    energy = execution["energy_balance_mwh"]
    residual = (energy["pcc_signed_mwh"] + energy["renewable_produced_mwh"] + energy["storage_discharged_mwh"]
                + energy["other_injection_mwh"] - energy["load_mwh"] - energy["storage_charged_mwh"]
                - energy["network_losses_mwh"])
    if abs(residual) > 1e-7:
        raise ValueError("unbalanced daily active energy")
    before = baseline["full_period_purchased_mwh"]
    after = bill["full_period_purchased_mwh"]
    expense = baseline["full_period_cost_cny"]
    current = bill["full_period_cost_cny"]
    return {
        "scope": "same_frozen_day_and_selected_plan_only", "matched_samples": count * 60,
        "baseline_mwh": before, "purchased_mwh": after, "reduction_pct": 100 * (before - after) / before,
        "purchase_headroom_mwh": .9 * before - after, "purchase_threshold_met": after <= .9 * before,
        "cost_baseline_cny": expense, "cost_cny": current, "cost_reduction_pct": 100 * (expense - current) / expense,
        "balance_residual_mwh": residual, "terminal_mwh": execution["terminal_storage_mwh"],
        "receiving_floor_mw": audit["native_ac_receiving_minima_mw"], "lines": audit["lines"],
        "network_checks": execution["network"]["checks"], "renewable_interventions": execution["capability_interventions"],
        "exchange": audit["sampled_exchange_import_positive"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("folder", "baseline", "binding", "execution", "audit", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--baseline-binding", type=Path,
                        help="prior selection evidence when verifying a fresh service event plan")
    args = parser.parse_args()
    raw = {key: getattr(args, key).read_bytes() for key in ("baseline", "binding", "execution", "audit")}
    baseline = json.loads(raw["baseline"])
    prior = args.baseline_binding
    if prior is not None:
        raw["baseline_binding"] = prior.read_bytes()
    if baseline["selector_binding_sha256"] != sha256(raw.get("baseline_binding", raw["binding"])).hexdigest():
        raise ValueError("selector evidence changed")
    if prior is not None:
        previous = json.loads(raw["baseline_binding"])
        active = json.loads(raw["binding"])
        audit = json.loads(raw["audit"])
        if (active["scope"] != "ordinary_service_and_independent_event_selection"
                or any(previous["sha256"][k] != active["sha256"][k] for k in ("case", "request"))
                or active["required_receiving_branches"] != previous["required_receiving_branches"]
                or active["identical_storage_tasks"] != previous["identical_storage_tasks"]
                or set(active["event_ids"].values()) != audit["completed_energy_tasks_mwh"].keys()
                or any(audit["completed_energy_tasks_mwh"][task] != audit["last_state"]["storage_energy_mwh"][key]
                       for key, task in active["event_ids"].items())):
            raise ValueError("baseline inputs, receiving scope, or terminal event identities differ")
    report = compare(args.folder, baseline, *(json.loads(raw[k]) for k in ("binding", "execution", "audit")))
    report["sha256"] = {key: sha256(data).hexdigest() for key, data in raw.items()}
    report["script_sha256"] = sha256(Path(__file__).read_bytes()).hexdigest()
    with args.output.open("x", encoding="utf8") as file:
        json.dump(report, file, indent=2, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
