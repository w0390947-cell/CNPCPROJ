"""New metadata does not silently recertify historical results."""

import json
from pathlib import Path

import pytest

from oilfield_energy.service import SCHEMA_VERSION, SimulationResult


def test_generated_result_schema_matches_python_authority():
    root = Path(__file__).resolve().parents[3]
    stored = json.loads(
        (root / "contracts/simulation/result.schema.json").read_text(encoding="utf-8")
    )
    assert stored == SimulationResult.model_json_schema()


def test_missing_accounting_metadata_remains_unknown_without_changing_costs():
    root = Path(__file__).resolve().parents[3]
    current = json.loads(
        (root / "web/frontend/tests/fixtures/synthetic-single-result.json").read_bytes()
    )
    assert current["economic_accounting_version"] == "dispatch-economics-v2"
    old = json.loads(json.dumps(current))
    old.pop("economic_accounting_version")
    old.pop("reference_economics")
    archived = json.dumps(old, ensure_ascii=False)
    restored = SimulationResult.model_validate(old)
    assert json.dumps(old, ensure_ascii=False) == archived
    assert restored.economic_accounting_version is None
    assert restored.reference_economics is None
    assert restored.metadata.schema_version == SCHEMA_VERSION
    expected = dict(old["executive_summary"])
    expected.pop("baseline_economic_cost_cny", None)
    expected["reference_plan_cost_cny"] = expected["optimized_economic_cost_cny"]
    expected["optimized_economic_cost_cny"] = None
    assert restored.executive_summary.model_dump(mode="json") == expected
    json.dumps(restored.model_dump(mode="json"), allow_nan=False)


@pytest.mark.parametrize("other_status", ["passed", "violated", "unknown", "not_computed"])
def test_archived_cost_check_is_removed_without_altering_other_verdicts(other_status):
    path = Path(__file__).resolve().parents[2] / "fixtures/jobs/historical-single-result.json"
    old = json.loads(path.read_bytes())
    other = old["validation_items"][0]
    other.update(assessment_status=other_status, passed=other_status == "passed")
    original = json.dumps(old, ensure_ascii=False)

    restored = SimulationResult.model_validate(old)
    assert json.dumps(old, ensure_ascii=False) == original
    assert restored.metadata.schema_version == SCHEMA_VERSION
    assert restored.executive_summary.overall_passed is (other_status == "passed")
    assert ("校核通过" in restored.executive_summary.headline) is (other_status == "passed")
    assert restored.validation_items[0].assessment_status == other_status
    assert [item.code for item in restored.validation_items] == [
        item["code"] for item in old["validation_items"] if item["code"] != "SINGLE_ECONOMIC_REQUIREMENT"
    ]
    assert "economic_improvement_percent" not in restored.model_dump_json()
    exported = restored.model_dump_json()
    assert not any(field in exported for field in ("baseline_economic_cost_cny", "p_grid_baseline_mw", '"baseline":'))
    assert SimulationResult.model_validate_json(exported).model_dump_json() == exported
