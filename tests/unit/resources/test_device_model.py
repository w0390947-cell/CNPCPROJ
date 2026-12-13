"""Independent analytic checks and compatibility of resource-owned physics."""

import json
from fractions import Fraction as F
from pathlib import Path

import pytest

from oilfield_energy.modules.control import api as old_api
from oilfield_energy.modules.control import contracts as old_contracts
from oilfield_energy.modules.resources import api, contracts


@pytest.mark.parametrize(
    "a,b,discharge,charge,delta,minimum,maximum",
    [
        (1, 1, F(1), F(0), -F(1, 30), -F(1, 30), F(0)),
        (-1, -1, F(0), F(1), F(1, 120), F(0), F(1, 120)),
        (1, -1, F(1, 4), F(1, 4), -F(1, 160), -F(1, 120), F(0)),
        (-1, 1, F(1, 4), F(1, 4), -F(1, 160), -F(1, 160), F(1, 480)),
        (0, 0, F(0), F(0), F(0), F(0), F(0)),
    ],
)
def test_hand_calculated_triangle_areas_and_interior_energy(
    a, b, discharge, charge, delta, minimum, maximum
):
    parameters = contracts.StorageEnergyParameters(
        step_minutes=1, eta_charge=0.5, eta_discharge=0.5
    )
    assert api.linear_power_means(F(a), F(b)) == (discharge, charge)
    assert api.linear_storage_energy(F(a), F(b), parameters) == delta
    assert api.linear_storage_extrema(F(a), F(b), parameters) == (minimum, maximum)


def test_control_names_are_the_same_implementation_and_type():
    for name in ("certify_device_transition", "execute_tube_command", "point_box", "tube_contains"):
        assert getattr(old_api, name) is getattr(api, name)
    assert old_api.certify_cluster_device_transition is api.certify_device_transition
    assert old_api.execute_cluster_device_command is api.execute_tube_command
    for name in (
        "TubeCommand",
        "TubeDeviceModel",
        "TubeResource",
        "TubeState",
        "TubeBox",
        "TubeTransition",
    ):
        assert getattr(old_contracts, name) is getattr(contracts, name)


def test_original_device_contract_schemas_and_optional_opening_bound():
    fixture = (
        Path(__file__).resolve().parents[2] / "fixtures/resources/cluster_device_v1.schema.json"
    )
    original = json.loads(fixture.read_text(encoding="utf-8"))
    current = {name: getattr(contracts, name).model_json_schema() for name in original}
    for resource in (
        current["TubeResource"],
        current["TubeDeviceModel"]["$defs"]["TubeResource"],
    ):
        assert resource["properties"].pop("endpoint_p_max_mw") == {
            "anyOf": [{"minimum": 0, "type": "number"}, {"type": "null"}],
            "default": None,
            "title": "Endpoint P Max Mw",
        }
    assert current == original


def test_nested_device_model_and_transition_round_trip():
    from oilfield_energy.kernel.intervals import Interval

    model = contracts.TubeDeviceModel(
        resources=(
            contracts.TubeResource(
                resource_id="battery",
                bus="b1",
                kind="storage",
                p=Interval(low=-1, high=1),
                q=Interval(low=-1, high=1),
                s_mva=2,
                alpha_p=0.5,
                ramp_p_mw=1,
            ),
        ),
        alpha_q=0.5,
        aggregate_q_ramp_mvar=1,
        step_minutes=1,
        energy_mwh=Interval(low=0, high=2),
        eta_charge=0.5,
        eta_discharge=0.5,
        context_id="independent-unit-case",
    )
    restored = contracts.TubeDeviceModel.model_validate_json(model.model_dump_json())
    assert restored == model
    assert "endpoint_p_max_mw" not in model.model_dump()["resources"][0]
    state = contracts.TubeState(p_mw=(0.5,), q_mvar=(0,), energy_mwh=1)
    command = contracts.TubeCommand(p_mw=(-0.5,), q_mvar=(0,))
    proof = api.certify_device_transition(restored, api.point_box(state), command)
    assert contracts.TubeTransition.model_validate_json(proof.model_dump_json()) == proof
    actual = api.execute_tube_command(restored, state, command)
    assert actual.p_mw == (0,)
    assert actual.energy_mwh == pytest.approx(1 - 1 / 120)
