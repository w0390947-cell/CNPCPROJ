"""The review format preserves physical multiplicity without solver prerequisites."""

import pytest
from pydantic import ValidationError

from oilfield_energy.workflows.research_case.contracts_inventory import NetworkInventory
from tests.support.network_inventory import catalog


def test_shared_bus_and_absent_resources_round_trip():
    model = NetworkInventory.model_validate(catalog())
    assert len(model.regions[0].resources) == 4
    assert model.regions[1].resources == []
    assert NetworkInventory.model_validate_json(model.model_dump_json()) == model


def test_unresolved_connection_is_not_a_valid_node_reference():
    data = catalog()
    data["ties"][0]["second_node"] = "missing"
    with pytest.raises(ValidationError, match="inter-region tie"):
        NetworkInventory.model_validate(data)
