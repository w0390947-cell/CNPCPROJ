"""Regional policy selection survives all projections and archive round trips."""

import json
from dataclasses import replace

import pytest

from oilfield_energy.bootstrap.adapters.project_dataset import build_synthetic_case, load_dataset
from oilfield_energy.bootstrap.adapters.simulation_case import make_case
from oilfield_energy.modules.studies.api import generate_inputs
from oilfield_energy.modules.studies.contracts import StudySpec


def test_default_regions_use_explicit_source_policies():
    case = build_synthetic_case(4)
    for microgrid in case.microgrids:
        expected = 0.30 if microgrid.name == "SC" else 0.333
        assert set(microgrid.wind_q_abs_over_p_max.values()) == {expected}
        assert microgrid.wind_q_abs_max_mvar
        assert microgrid.wind_capacity_provenance


def test_v2_requires_policy_and_capacity_provenance():
    source = json.loads(load_dataset()[0].regions[0].model_dump_json())
    del source["wind_reactive_policy"]
    with pytest.raises(ValueError, match="explicit wind reactive policy"):
        StudySpec.model_validate_json(json.dumps(source))
    source = json.loads(load_dataset()[0].regions[0].model_dump_json())
    source["resources"][0].pop("capacity_provenance")
    with pytest.raises(ValueError, match="capacity provenance"):
        StudySpec.model_validate_json(json.dumps(source))


def test_policy_is_not_inferred_from_region_name():
    spec = load_dataset()[0].regions[1]
    renamed = spec.model_copy(update={"region_id": "SC"})
    network = build_synthetic_case(4).microgrids[1].network_model_v2
    case = make_case(renamed, network, generate_inputs(renamed)[0])
    assert set(case.microgrids[0].wind_q_abs_over_p_max.values()) == {0.333}


def test_policy_cannot_be_widened_by_a_downstream_parameter_override():
    sc = build_synthetic_case(4).microgrids[0]
    with pytest.raises(ValueError, match="exceeds the selected policy"):
        replace(sc, wind_q_abs_over_p_max={bus: 0.333 for bus in sc.wind_capacity_mw})


def test_historical_v1_recipe_retains_its_original_ratio_and_no_new_rating_constraint():
    current = load_dataset()[0].regions[0]
    payload = json.loads(current.model_dump_json())
    payload["schema_version"] = "shancheng-simulation-v1"
    payload["revision"] = "historical-v1"
    payload.pop("wind_reactive_policy")
    for resource in payload["resources"]:
        resource.pop("capacity_provenance", None)
    old = StudySpec.model_validate_json(json.dumps(payload))
    network = build_synthetic_case(4).microgrids[0].network_model_v2
    case = make_case(old, network, generate_inputs(old)[0])
    mg = case.microgrids[0]
    assert mg.wind_reactive_policy is None
    assert mg.wind_q_abs_max_mvar is None
    assert all(ratio == pytest.approx(0.328) for ratio in mg.wind_q_abs_over_p_max.values())
