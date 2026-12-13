"""Present archived simulation receipts under the current result contract."""

from typing import cast


def _fields(value: object) -> dict[str, object] | None:
    # The result contract validates field values after projecting legacy keys.
    return cast(dict[str, object], value) if isinstance(value, dict) else None


def current_result_view(record: dict[str, object], current_version: str) -> dict[str, object]:
    record = _without_storage_comparison(record)
    metadata = _fields(record.get("metadata"))
    if metadata is not None and metadata.get("scenario_type") == "single_microgrid":
        summary = _fields(record.get("executive_summary"))
        if summary is not None and summary.get("optimized_economic_cost_cny") is not None:
            record["executive_summary"] = {
                **summary,
                "reference_plan_cost_cny": summary["optimized_economic_cost_cny"],
                "optimized_economic_cost_cny": None,
            }
            comparison = _fields(record.get("comparison"))
            if comparison is not None:
                record["comparison"] = {
                    k: v for k, v in comparison.items() if k != "optimized_economic_cost_cny"
                }
    if metadata is None or metadata.get("schema_version") == current_version:
        return record
    view = record.copy()
    archived_version = metadata.get("schema_version")
    if archived_version in ("2.0.0", "3.0.0"):
        view["metadata"] = {**metadata, "schema_version": current_version}
    if archived_version == "3.0.0":
        return view

    economics = _fields(view.get("reference_economics"))
    if economics is not None:
        view["reference_economics"] = {
            key: value
            for key, value in economics.items()
            if key != "formal_ten_percent_requirement_certified"
        }

    items = view.get("validation_items")
    summary = _fields(view.get("executive_summary"))
    if (
        metadata.get("scenario_type") != "single_microgrid"
        or summary is None
        or not isinstance(items, list)
    ):
        return view
    retired_failure = False
    remaining: list[object] = []
    archived_items = cast(list[object], items)
    for item in archived_items:
        fields = _fields(item)
        if fields is not None and fields.get("code") == "SINGLE_ECONOMIC_REQUIREMENT":
            retired_failure = retired_failure or fields.get("passed") is False
        else:
            remaining.append(item)
    if len(remaining) == len(archived_items):
        return view
    view["validation_items"] = remaining
    # Only lift a failed verdict when the retired check explains the failure
    # and every remaining check has affirmative evidence.
    all_passed = bool(remaining) and all(
        (fields := _fields(item)) is not None
        and fields.get("passed") is True
        and fields.get("assessment_status") in (None, "passed")
        for item in remaining
    )
    passed = all_passed and (retired_failure or summary.get("overall_passed") is True)
    if (
        isinstance(summary.get("overall_passed"), bool)
        and "headline" in summary
        and passed != summary["overall_passed"]
    ):
        view["executive_summary"] = {
            **summary,
            "overall_passed": passed,
            "headline": "单微电网动态规划与执行闭环校核通过"
            if passed
            else "单微电网存在未通过的校核项",
        }
    return view


def _without_storage_comparison(record: dict[str, object]) -> dict[str, object]:
    """Discard the retired counterfactual at read time without changing the archive."""
    view = record.copy()

    def without(section: object, *keys: str) -> object:
        fields = _fields(section)
        return (
            {key: value for key, value in fields.items() if key not in keys}
            if fields is not None
            else section
        )

    for section, keys in (
        ("executive_summary", ("baseline_economic_cost_cny", "economic_improvement_percent")),
        (
            "comparison",
            (
                "baseline_economic_cost_cny",
                "baseline_peak_import_mw",
                "economic_improvement_percent",
            ),
        ),
        ("solver", ("baseline",)),
    ):
        if section in view:
            view[section] = without(view[section], *keys)
    timeseries = view.get("timeseries")
    if isinstance(timeseries, list):
        view["timeseries"] = [
            without(point, "p_grid_baseline_mw") for point in cast(list[object], timeseries)
        ]
    quality = _fields(view.get("computation_quality"))
    if quality is not None:
        quality = quality.copy()
        for section in ("reference_optimizations", "reference_ac_recovery"):
            if section in quality:
                quality[section] = without(quality[section], "baseline")
        view["computation_quality"] = quality
    validation_items = view.get("validation_items")
    if isinstance(validation_items, list):
        view["validation_items"] = [
            item
            for item in cast(list[object], validation_items)
            if (fields := _fields(item)) is None or fields.get("scope") != "baseline"
        ]
    return view
