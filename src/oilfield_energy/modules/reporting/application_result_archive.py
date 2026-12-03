"""Present archived simulation receipts under the current result contract."""

from typing import Any


def current_result_view(record: dict[str, Any], current_version: str) -> dict[str, Any]:
    record = _without_storage_comparison(record)
    metadata = record.get("metadata")
    if isinstance(metadata, dict) and metadata.get("scenario_type") == "single_microgrid":
        summary = record.get("executive_summary")
        if isinstance(summary, dict) and summary.get("optimized_economic_cost_cny") is not None:
            record["executive_summary"] = {
                **summary, "reference_plan_cost_cny": summary["optimized_economic_cost_cny"],
                "optimized_economic_cost_cny": None,
            }
            if isinstance(record.get("comparison"), dict):
                record["comparison"] = {k: v for k, v in record["comparison"].items() if k != "optimized_economic_cost_cny"}
    if not isinstance(metadata, dict) or metadata.get("schema_version") == current_version:
        return record
    view = record.copy()
    archived_version = metadata.get("schema_version")
    if archived_version in ("2.0.0", "3.0.0"):
        view["metadata"] = {**metadata, "schema_version": current_version}
    if archived_version == "3.0.0":
        return view

    economics = view.get("reference_economics")
    if isinstance(economics, dict):
        view["reference_economics"] = {
            key: value for key, value in economics.items() if key != "formal_ten_percent_requirement_certified"
        }

    items = view.get("validation_items")
    summary = view.get("executive_summary")
    if (
        metadata.get("scenario_type") != "single_microgrid"
        or not isinstance(summary, dict)
        or not isinstance(items, list)
    ):
        return view
    retired_failure = False
    remaining = []
    for item in items:
        if isinstance(item, dict) and item.get("code") == "SINGLE_ECONOMIC_REQUIREMENT":
            retired_failure = retired_failure or item.get("passed") is False
        else:
            remaining.append(item)
    if len(remaining) == len(items):
        return view
    view["validation_items"] = remaining
    # Only lift a failed verdict when the retired check explains the failure
    # and every remaining check has affirmative evidence.
    all_passed = bool(remaining) and all(
        isinstance(item, dict)
        and item.get("passed") is True
        and item.get("assessment_status") in (None, "passed")
        for item in remaining
    )
    passed = all_passed and (retired_failure or summary.get("overall_passed") is True)
    if isinstance(summary.get("overall_passed"), bool) and "headline" in summary and passed != summary["overall_passed"]:
        view["executive_summary"] = {
            **summary,
            "overall_passed": passed,
            "headline": "单微电网动态规划与执行闭环校核通过" if passed else "单微电网存在未通过的校核项",
        }
    return view


def _without_storage_comparison(record: dict[str, Any]) -> dict[str, Any]:
    """Discard the retired counterfactual at read time without changing the archive."""
    view = record.copy()

    def without(fields: Any, *keys: str) -> Any:
        return {key: value for key, value in fields.items() if key not in keys} if isinstance(fields, dict) else fields

    for section, keys in (
        ("executive_summary", ("baseline_economic_cost_cny", "economic_improvement_percent")),
        ("comparison", ("baseline_economic_cost_cny", "baseline_peak_import_mw", "economic_improvement_percent")),
        ("solver", ("baseline",)),
    ):
        if section in view:
            view[section] = without(view[section], *keys)
    if isinstance(view.get("timeseries"), list):
        view["timeseries"] = [without(point, "p_grid_baseline_mw") for point in view["timeseries"]]
    if isinstance(view.get("computation_quality"), dict):
        quality = view["computation_quality"].copy()
        for section in ("reference_optimizations", "reference_ac_recovery"):
            if section in quality:
                quality[section] = without(quality[section], "baseline")
        view["computation_quality"] = quality
    if isinstance(view.get("validation_items"), list):
        view["validation_items"] = [
            item for item in view["validation_items"]
            if not isinstance(item, dict) or item.get("scope") != "baseline"
        ]
    return view
