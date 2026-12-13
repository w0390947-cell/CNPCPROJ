"""Business entries must share one authority, independently of legacy fixtures."""

import json
from pathlib import Path

import numpy as np
import pytest

from oilfield_energy.bootstrap.adapters.project_dataset import (
    build_synthetic_case,
    load_dataset,
    study_recipe,
)
from oilfield_energy.bootstrap.adapters.simulation_case import make_case
from oilfield_energy.bootstrap.adapters.simulation_files import load_study, validate_json
from oilfield_energy.bootstrap.study_inputs import generate_study_inputs
from oilfield_energy.modules.measurements.adapters.local_files import LocalDatasetReader
from oilfield_energy.modules.measurements.adapters.manifest_json import JsonManifestDecoder
from oilfield_energy.modules.measurements.api import CaptureDataset
from oilfield_energy.modules.studies.api import generate_inputs
from oilfield_energy.modules.studies.contracts import UnifiedDataset
from oilfield_energy.service import ScenarioType, SimulationRequest, run_simulation
from oilfield_energy.bootstrap.adapters.study_json import encode_study_json


def test_snapshot_bytes_preserve_utf8_and_line_endings():
    assert encode_study_json({"站": ("新寨", 0.25)}) == (
        '{\n  "站": [\n    "新寨",\n    0.25\n  ]\n}'.encode("utf-8")
    )


def test_packaged_case_and_study_share_ratings_topology_and_day_ahead_profiles(tmp_path):
    direct = build_synthetic_case()
    assert [len(m.buses) for m in direct.microgrids] == [10, 7, 7]
    for reference in direct.microgrids:
        spec = study_recipe(reference.name)
        projected = make_case(spec, reference.network_model_v2, generate_inputs(spec)[0])
        assert json.loads(encode_study_json(projected.microgrids[0])) == json.loads(
            encode_study_json(reference)
        )
        np.testing.assert_array_equal(projected.price_cny_per_mwh, direct.price_cny_per_mwh)
    generate_study_inputs(None, tmp_path / "field")
    assert not (tmp_path / "field/scenarios.json").exists()
    captured = CaptureDataset(LocalDatasetReader(), JsonManifestDecoder()).capture(
        tmp_path / "field/manifest.json"
    )
    spec, day, intraday, plant = load_study(captured)
    assert spec == study_recipe()
    assert (day, intraday, plant) == generate_inputs(spec)
    assert day != intraday


@pytest.mark.parametrize("steps", [1, 7, 8, 24, 96, 288])
def test_packaged_resampling_does_not_mutate_source(steps):
    case = build_synthetic_case(steps)
    assert len(case.time_hours) == steps
    for microgrid in case.microgrids:
        for profiles in (microgrid.load_p_mw, microgrid.load_q_mvar,
                         microgrid.wind_available_mw, microgrid.pv_available_mw):
            assert all(len(values) == steps for values in profiles.values())
    case.microgrids[0].load_p_mw["SC_MAIN"][0] = -99
    assert build_synthetic_case(steps).microgrids[0].load_p_mw["SC_MAIN"][0] > 0


def test_dataset_region_identity_mismatch_fails_closed():
    dataset, _ = load_dataset()
    raw = json.loads(dataset.model_dump_json())
    raw["regions"][0]["revision"] = "different"
    with pytest.raises(ValueError, match="identity mismatch"):
        UnifiedDataset.model_validate_json(json.dumps(raw), strict=True)


@pytest.mark.parametrize(("region", "accepted_targets"), [("SC", 7), ("YA_B", 8), ("YA_C", 8)])
def test_real_single_microgrid_solver_uses_authoritative_topology(region, accepted_targets):
    result = run_simulation(SimulationRequest(region=region, steps=8))
    assert result.metadata.dataset_sha256 == load_dataset()[1]
    assert {"dataset_id", "dataset_revision"}.isdisjoint(result.metadata.model_dump())
    assert len(result.topology_nodes) == (10 if region == "SC" else 7)
    execution = result.single_execution
    assert execution is not None and execution.completed_minutes == 120
    checks = {item.code: item for item in result.validation_items}
    assert checks["AC_NETWORK"].passed
    assert checks["SINGLE_SAFETY_CONTINUATION"].passed
    assert checks["SINGLE_TARGET_ACCEPTANCE"].actual == accepted_targets
    assert checks["SINGLE_TARGET_ACCEPTANCE"].limit == 8
    assert result.executive_summary.overall_passed is (accepted_targets == 8)


def test_real_cluster_uses_unified_inputs():
    for scenario in (ScenarioType.CLUSTER_COORDINATION,):
        result = run_simulation(SimulationRequest(scenario_type=scenario, steps=8))
        assert result.metadata.dataset_sha256 == load_dataset()[1]
        assert {"dataset_id", "dataset_revision"}.isdisjoint(result.metadata.model_dump())
        assert result.executive_summary.overall_passed == all(
            i.passed for i in result.validation_items
        )
        if scenario is ScenarioType.CLUSTER_COORDINATION:
            assert len(result.cluster_execution.stages) == 3
            assert result.cluster_execution.dataset_sha256 == load_dataset()[1]


def test_generated_web_facts_match_authority():
    root = Path(__file__).resolve().parents[3]
    facts = json.loads(
        (root / "web/frontend/shared/api/generated/dataset-facts.json").read_text(encoding="utf-8")
    )
    assert facts["sha256"] == load_dataset()[1]
    assert facts["regions"]["SC"]["loadScaleMw"] == 14.0


@pytest.mark.parametrize(
    "raw", [b'{"seed":1,"seed":2}', b'{"value":NaN}', b'{"outer":{"x":1,"x":2}}']
)
def test_duplicate_and_nonstandard_json_rejected(raw):
    with pytest.raises(ValueError):
        validate_json(raw)


def test_generated_inputs_are_reproducible_and_tampering_is_rejected(tmp_path):
    for name in ("first", "second"):
        generate_study_inputs(None, tmp_path / name)
    first, second = tmp_path / "first", tmp_path / "second"
    for path in first.iterdir():
        if path.is_file():
            assert path.read_bytes() == (second / path.name).read_bytes()
    (second / "plant.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        CaptureDataset(LocalDatasetReader(), JsonManifestDecoder()).capture(
            second / "manifest.json"
        )
